from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import re
import unicodedata
from odoo import api, fields, models

from .bo_sync_rules import (
    BO_SKIP_INTERNAL, BO_SKIP_OTHER_BO_ACCOUNT, bo_customer_exclusion, bo_name_key,
    bo_pick_link_partner,
)


DUMMY_PHONES = {'00000000', '56900000000', '900000000'}

# Marca que el upsert de clientes agrega al mensaje cuando la línea debe quedar
# en revisión manual (posible duplicado, o email de una empresa/usuario interno).
BO_REVIEW_HINT = 'REVISAR:'
# BO reemplaza el email de las cuentas purgadas por purged-<hash>@invalid.oulalab.com.
BO_PURGED_EMAIL_DOMAIN = '@invalid.oulalab.com'


def normalize_text(value):
    if not value:
        return ''
    nfkd = unicodedata.normalize('NFKD', str(value))
    ascii_str = ''.join(c for c in nfkd if not unicodedata.combining(c))
    return re.sub(r'\s+', ' ', ascii_str).strip().lower()


def parse_bo_iso_datetime(dt_str):
    if not dt_str:
        return False, 0
    raw = str(dt_str).strip()
    if not raw:
        return False, 0
    try:
        iso_val = raw.replace('Z', '+00:00')
        dt_aware = datetime.fromisoformat(iso_val)
        if dt_aware.tzinfo is None:
            dt_aware = dt_aware.replace(tzinfo=timezone.utc)
        dt_utc_naive = dt_aware.astimezone(timezone.utc).replace(tzinfo=None)
        dt_santiago = dt_aware.astimezone(ZoneInfo('America/Santiago'))
        return dt_utc_naive, dt_santiago.hour
    except ValueError:
        return False, 0


def is_valid_phone(phone_str):
    if not phone_str:
        return False
    digits = re.sub(r'\D', '', str(phone_str))
    if len(digits) < 8:
        return False
    return digits not in DUMMY_PHONES and digits[-8:] != '00000000'


class ResPartner(models.Model):
    _inherit = 'res.partner'

    x_bo_last_sync_at = fields.Datetime(string='Fecha Sync Contacto BO', readonly=True, copy=False)
    x_bo_brand_uuid = fields.Char(string='UUID Marca BO', index=True, copy=False)
    x_bo_brand_slug = fields.Char(string='Slug Marca BO', copy=False)
    x_bo_client_id = fields.Char(string='BO Client ID', index=True, copy=False)
    x_bo_client_name = fields.Char(string='Nombre Cliente BO', copy=False)
    x_bo_client_last_name = fields.Char(string='Apellido Cliente BO', copy=False)
    x_bo_client_email = fields.Char(string='Email Cliente BO', copy=False)
    x_bo_client_mobile = fields.Char(string='Teléfono Cliente BO', copy=False)
    x_bo_client_commune_id = fields.Char(string='Comuna ID Cliente BO', copy=False)
    x_bo_active = fields.Boolean(string='Cliente Activo BO', copy=False)
    x_bo_created_at = fields.Datetime(string='Fecha Alta BO', copy=False)

    @api.model
    def _deduce_name_from_email(self, email, is_lead=False):
        email_clean = (email or '').strip().lower()
        if not email_clean or '@' not in email_clean:
            return '', '', email_clean
        local = email_clean.split('@', 1)[0]
        # Separar por puntos, guiones o guiones bajos (ej. "juliana.suarez" -> "Juliana", "Suarez")
        parts = [p for p in re.split(r'[._\-]+', local) if p and not p.isdigit()]
        # Filtrar prefijos genéricos que no son nombres reales
        generic_prefixes = {'info', 'contacto', 'ventas', 'admin', 'hola', 'soporte', 'noreply', 'test', 'prueba', 'lead'}
        if len(parts) >= 2 and parts[0].lower() not in generic_prefixes:
            first_d = parts[0].capitalize()
            last_d = ' '.join(p.capitalize() for p in parts[1:])
            return first_d, last_d, f"{first_d} {last_d}".strip()
        if len(parts) == 1 and len(parts[0]) >= 3 and parts[0].lower() not in generic_prefixes and not any(c.isdigit() for c in parts[0]):
            first_d = parts[0].capitalize()
            return first_d, '', first_d
        fallback = f"Lead {email_clean}" if is_lead else email_clean
        return '', '', fallback

    @api.model
    def _is_personal_rut(self, vat):
        """True solo para RUT de persona natural (cuerpo < 50.000.000).

        Un RUT de empresa (>=50M) NO identifica a una persona: dos contactos que
        trabajan en la misma empresa comparten ese RUT (p. ej. Olga y Margarita
        con el RUT de su empleador) y no deben tratarse como la misma persona.
        """
        raw = re.sub(r'[^0-9kK]', '', (vat or '').upper())
        body = raw[:-1] if len(raw) > 1 else raw  # quitar dígito verificador
        body = re.sub(r'\D', '', body)
        try:
            return bool(body) and int(body) < 50_000_000
        except ValueError:
            return False

    @api.model
    def _find_bo_partner(self, email=None, phone=None, name=None, vat=None):
        """Localiza el contacto BO existente para evitar duplicarlo.

        Orden de match, del más fuerte al más débil:
          0. RUT (vat) de persona natural: si el cliente actualizó su email, un
             registro con el mismo RUT reutiliza su contacto. Los RUT de empresa
             se ignoran (varios contactos los comparten).
          1. email (email_normalized / email / x_studio_bo_client_email).
          2. teléfono (últimos 8 dígitos).
          3. nombre: exacto; luego subconjunto de tokens en cualquier dirección
             ("Magdalena Rodriguez" <-> "Magdalena Rodriguez Garces"), de modo
             que un email distinto del mismo cliente no genere un duplicado.
        Devuelve un recordset vacío si no hay coincidencia.
        """
        # 0. RUT de persona natural (identidad fuerte). "76.123.456-7" / "CL...".
        #    Solo contactos principales (type='contact'), no sub-direcciones.
        vat_clean = re.sub(r'[.\s]', '', (vat or '')).strip().upper()
        if vat_clean and self._is_personal_rut(vat_clean):
            compact = vat_clean[2:] if vat_clean.startswith('CL') else vat_clean
            if compact:
                partner = self.search([
                    ('type', '=', 'contact'),
                    '|', '|',
                    ('vat', '=ilike', vat_clean),
                    ('vat', '=ilike', compact),
                    ('vat', '=ilike', 'CL%s' % compact),
                ], limit=1)
                if partner:
                    return partner

        email_clean = (email or '').strip().lower()
        if email_clean:
            partner = self.search(
                ['|', ('email_normalized', '=', email_clean), ('email', '=ilike', email_clean)],
                limit=1,
            )
            if partner:
                return partner
            if 'x_studio_bo_client_email' in self._fields:
                partner = self.search([('x_studio_bo_client_email', '=ilike', email_clean)], limit=1)
                if partner:
                    return partner

        if is_valid_phone(phone):
            digits = re.sub(r'\D', '', str(phone))[-8:]
            partner = self.search([('phone', 'ilike', digits)], limit=1)
            if partner:
                return partner

        name_clean = (name or '').strip()
        if name_clean:
            partner = self.search([('name', '=ilike', name_clean)], limit=1)
            if partner:
                return partner
            target_norm = normalize_text(name_clean)
            tokens = [t for t in target_norm.split(' ') if len(t) >= 2]
            if tokens:
                candidates = self.search([('name', 'ilike', tokens[0]), ('is_company', '=', False)], limit=40)
                inc_set = set(tokens)
                for cand in candidates:
                    cand_norm = normalize_text(cand.name)
                    cand_set = {t for t in cand_norm.split(' ') if len(t) >= 2}
                    # Mismo contacto si: los nombres son idénticos; el nombre
                    # entrante es subconjunto del candidato (comportamiento previo);
                    # o el nombre del candidato (>=2 tokens: nombre + apellido) es
                    # subconjunto del entrante. Este último caso evita duplicar a
                    # quien cambió de email: "Magdalena Rodriguez" (existente) vs
                    # "Magdalena Rodriguez Garces" (registro nuevo con otro correo).
                    if (cand_norm == target_norm
                            or all(tok in cand_set for tok in tokens)
                            or (len(cand_set) >= 2 and cand_set <= inc_set)):
                        return cand
                if 'x_studio_bo_client_name' in self._fields:
                    bo_cands = self.search([('x_studio_bo_client_name', 'ilike', tokens[0])], limit=40)
                    for cand in bo_cands:
                        bo_full = normalize_text(f"{cand.x_studio_bo_client_name or ''} {cand.x_studio_bo_client_last_name or ''}")
                        if bo_full == target_norm:
                            return cand
        return self.browse()

    def _is_bo_protected_partner(self):
        """True si el sync de clientes BO no debe escribir en este contacto:
        empresas y contactos de usuarios internos activos.

        Un cliente BO es siempre una persona. En dic-2026 el match por teléfono
        o nombre pegó cuentas BO de personas a empresas (Aida Digital, Sordo y
        Cía.) y a usuarios internos, y les pisó el email.
        """
        self.ensure_one()
        return bool(self.is_company or any(not user.share for user in self.user_ids))

    @api.model
    def _find_bo_customer_partner(self, email=None, bo_client_id=None):
        """Contacto de un cliente BO solo por identidad EXACTA: ID de cliente BO,
        email principal o x_studio_bo_client_email. Nunca por teléfono ni nombre,
        que pegaban cuentas de otras personas a contactos existentes.

        Devuelve (contacto, protegido). `protegido` es un contacto que coincidió
        pero que el sync no debe tocar (empresa o usuario interno); sirve para
        dejar la línea en revisión con el motivo.
        """
        protected = self.browse()
        email_clean = (email or '').strip().lower()
        client_id = (bo_client_id or '').strip()
        domains = []
        if client_id:
            domains.append([('x_bo_client_id', '=', client_id)])
        if email_clean:
            domains.append(['|', ('email_normalized', '=', email_clean), ('email', '=ilike', email_clean)])
            if 'x_studio_bo_client_email' in self._fields:
                domains.append([('x_studio_bo_client_email', '=ilike', email_clean)])
        for domain in domains:
            for cand in self.search(domain, limit=20):
                if cand._is_bo_protected_partner():
                    protected = protected or cand
                    continue
                return cand, protected
        return self.browse(), protected

    @api.model
    def _bo_identity_siblings(self, partner):
        """Otros contactos que son la misma persona que `partner` (mismo RUT o
        mismo nombre+apellido), para consolidar datos repartidos por duplicados
        de email. Solo lectura; no fusiona. Devuelve un recordset sin `partner`.

        Se usa para sanar casos ya existentes: un pedido ligado al contacto sin
        contrato puede así encontrar el contrato en el contacto hermano con RUT.
        """
        if not partner:
            return self.browse()
        sibs = self.browse()
        # Por RUT de persona natural (fuerte). Se ignoran RUT de empresa, que
        # varios contactos comparten, y las sub-direcciones (type!='contact').
        vat_clean = re.sub(r'[.\s]', '', (partner.vat or '')).strip().upper()
        if vat_clean and self._is_personal_rut(vat_clean):
            compact = vat_clean[2:] if vat_clean.startswith('CL') else vat_clean
            if compact:
                sibs |= self.search([
                    ('id', '!=', partner.id),
                    ('type', '=', 'contact'),
                    '|', '|',
                    ('vat', '=ilike', vat_clean),
                    ('vat', '=ilike', compact),
                    ('vat', '=ilike', 'CL%s' % compact),
                ])
        # Por nombre (bidireccional, >=2 tokens compartidos).
        target = normalize_text(partner.name or '')
        tokens = [t for t in target.split(' ') if len(t) >= 2]
        if tokens:
            inc_set = set(tokens)
            for cand in self.search(
                [('id', '!=', partner.id), ('name', 'ilike', tokens[0]),
                 ('is_company', '=', False), ('type', '=', 'contact')],
                limit=60,
            ):
                cand_norm = normalize_text(cand.name)
                cand_set = {t for t in cand_norm.split(' ') if len(t) >= 2}
                if (cand_norm == target
                        or all(t in cand_set for t in tokens)
                        or (len(cand_set) >= 2 and cand_set <= inc_set)):
                    sibs |= cand
        return sibs

    @api.model
    def _filter_existing_fields(self, vals):
        return {k: v for k, v in vals.items() if k in self._fields}

    @api.model
    def upsert_from_bo_brand(self, row, dry_run=False):
        brand_uuid = (row.get('Id') or row.get('ID') or '').strip()
        name = (row.get('Nombre') or '').strip()
        slug = (row.get('Slug') or '').strip()
        desc = (row.get('Descripción') or '').strip()

        if not name:
            return 'skipped', self.browse(), 'Fila de marca sin Nombre.'

        domain = [('name', '=ilike', name)]
        if brand_uuid:
            domain = ['|', ('x_bo_brand_uuid', '=', brand_uuid)] + domain
        partner = self.search(domain, limit=1)

        Tag = self.env['product.tag']
        if not dry_run and not Tag.search([('name', '=ilike', name)], limit=1):
            Tag.create({'name': name})

        vals = {
            'name': name,
            'company_type': 'company',
            'is_company': True,
            'supplier_rank': 1,
            'x_bo_brand_slug': slug or False,
            'x_bo_last_sync_at': fields.Datetime.now(),
        }
        if brand_uuid:
            vals['x_bo_brand_uuid'] = brand_uuid
        if desc:
            vals['comment'] = desc

        if partner:
            if not dry_run:
                partner.write(self._filter_existing_fields(vals))
            return 'updated', partner, f"Marca actualizada ({name})"

        if not dry_run:
            partner = self.create(self._filter_existing_fields(vals))
        return 'created', partner, f"Marca creada ({name})"

    @api.model
    def _bo_link_candidates(self, full_name, phone_raw):
        """Contactos parecidos a un cliente BO (mismo nombre o mismo teléfono), como dicts
        para bo_pick_link_partner. Solo personas; empresas y usuarios internos van
        marcados como protegidos y nunca se vinculan."""
        found = self.browse()
        name = (full_name or '').strip()
        if name:
            found |= self.search([('type', '=', 'contact'), ('name', '=ilike', name)], limit=10)
        if is_valid_phone(phone_raw):
            digits = re.sub(r'\D', '', str(phone_raw))[-8:]
            found |= self.search([('type', '=', 'contact'), ('phone', 'ilike', digits)], limit=10)
        similar = self._find_bo_partner(phone=phone_raw, name=full_name)
        found |= similar
        return [{
            'id': cand.id,
            'name': cand.name or '',
            'phone_digits': re.sub(r'\D', '', cand.phone or ''),
            'protected': cand.id == 1 or cand._is_bo_protected_partner(),
            'internal': cand._is_bo_team_partner(),
        } for cand in found]

    def _is_bo_team_partner(self):
        """True si el contacto es de la compañía (id 1) o de alguien del equipo: tiene un usuario
        interno, aunque esté archivado, o su email es de un dominio interno. Una cuenta BO que
        calza con este contacto es una cuenta interna, no una clienta."""
        self.ensure_one()
        if self.id == 1:
            return True
        if self.is_company:
            return False
        users = self.with_context(active_test=False).user_ids
        if any(not user.share for user in users):
            return True
        return bo_customer_exclusion(self.email or '').startswith(BO_SKIP_INTERNAL)

    def _bo_link_existing_partner(self, full_name, phone_raw, bo_client_id, email=''):
        """Vincula un cliente BO con email nuevo a la persona que ya existe en Odoo, en vez de
        crear un duplicado. Devuelve (resultado, nota):
          * resultado: ('link', contacto, motivo) para vincular; la tupla final de upsert
            ('skipped', contacto, mensaje) si es un usuario interno, si la persona ya está ligada
            a OTRA cuenta BO o si hay parecidos sin uno único; None si no hay parecidos (crear).
          * nota: texto de revisión cuando se vincula, para dejar la línea en revisión.
        El vínculo mismo lo hace upsert_from_bo_customer al escribir el ID y el email de BO.
        """
        candidates = self._bo_link_candidates(full_name, phone_raw)
        if not candidates:
            return None, ''
        phone_digits = re.sub(r'\D', '', phone_raw or '') if is_valid_phone(phone_raw) else ''
        pick_id, motivo = bo_pick_link_partner(full_name, phone_digits, candidates)
        if not pick_id:
            # La misma persona es un usuario interno (p. ej. una cuenta BO personal de alguien
            # del equipo): cuenta interna, no se crea ni se vincula.
            internos = [dict(c, protected=False) for c in candidates if c.get('internal')]
            internal_id, _m = bo_pick_link_partner(full_name, phone_digits, internos)
            # Varios contactos con el mismo nombre, todos del equipo (p. ej. dos fichas de la
            # misma persona interna): también es cuenta interna.
            same_name = [c for c in candidates if bo_name_key(c['name']) == bo_name_key(full_name)]
            if not internal_id and same_name and all(c.get('internal') for c in same_name):
                internal_id = same_name[0]['id']
            if internal_id:
                internal = self.browse(internal_id)
                return ('skipped', internal, (
                    f"Cuenta interna: {internal.display_name} (id {internal.id}) es del equipo; "
                    "no se crea un contacto aparte."
                )), ''
            # Hay parecidos (incluso una empresa) pero ninguno único y vinculable: no se crea
            # un contacto nuevo; queda como alerta para vincular o crear a mano.
            names = ', '.join(f"{c['name']} (id {c['id']})" for c in candidates)
            return ('skipped', self.browse(), (
                f"{BO_REVIEW_HINT} posible duplicado de {names}: {motivo}. No se crea un contacto "
                "nuevo; vincular a mano si corresponde."
            )), ''
        partner = self.browse(pick_id)
        if partner._is_bo_team_partner():
            return ('skipped', partner, (
                f"Cuenta interna: {partner.display_name} (id {partner.id}) es del equipo; "
                "no se crea ni se vincula un contacto."
            )), ''
        # La persona ya tiene otra cuenta BO (otro ID u otro email de BO): no se pisa ni se
        # duplica. Queda como alerta, porque puede ser una clienta con dos cuentas en BO.
        current_bo_id = (getattr(partner, 'x_bo_client_id', '') or '').strip()
        current_bo_email = (getattr(partner, 'x_studio_bo_client_email', '')
                            or getattr(partner, 'x_bo_client_email', '') or '').strip().lower()
        other_id = bool(bo_client_id and current_bo_id and current_bo_id != bo_client_id)
        other_email = bool(email and current_bo_email and current_bo_email != email.strip().lower())
        if other_id or other_email:
            otra = current_bo_id if other_id else current_bo_email
            return ('skipped', partner, (
                f"{BO_REVIEW_HINT} {BO_SKIP_OTHER_BO_ACCOUNT}: {partner.display_name} (id {partner.id}) "
                f"ya está ligada a otra cuenta BO ({otra}); no se crea un duplicado ni se pisa."
            )), ''
        return ('link', partner, motivo), ''

    def upsert_from_bo_customer(self, row, dry_run=False, is_lead_source=False):
        bo_client_id = (row.get('ID') or row.get('Id') or row.get('BO Client ID') or '').strip()
        first_name = (row.get('Nombre') or '').strip()
        last_name = (row.get('Apellido') or '').strip()
        email = (row.get('Email') or row.get('Correo') or '').strip().lower()
        phone_raw = (row.get('Teléfono') or '').strip()
        bo_commune = (row.get('Comuna') or '').strip()
        app_address = (row.get('Dirección app') or '').strip()
        active_raw = str(row.get('Activo', '')).strip().lower()
        bo_active = active_raw in ('true', '1', 'si', 'sí', 'yes', 'activo')
        created_at_str = (row.get('Fecha de alta') or '').strip()

        if not email and not first_name and not last_name:
            return 'skipped', self.browse(), 'Fila sin email ni nombre.'

        if email.endswith(BO_PURGED_EMAIL_DOMAIN):
            return 'skipped', self.browse(), f'Cuenta BO purgada ({email}): no se crea ni se actualiza el contacto.'

        # Cuentas del equipo, de proveedores y buzones de rol: nunca son clientas, no se crea
        # ni se actualiza ningún contacto (antes quedaban como contactos aparte en revisión).
        exclusion = bo_customer_exclusion(email)
        if exclusion:
            return 'skipped', self.browse(), f"{exclusion}; no se crea ni se actualiza el contacto."

        # Si Nombre contiene nombre y apellido juntos (ej. desde Leads) y Apellido viene vacío, separar
        if first_name and not last_name and ' ' in first_name and not first_name.lower().startswith('lead '):
            tokens = first_name.split()
            first_name = tokens[0]
            last_name = ' '.join(tokens[1:])

        # Si faltan Nombre y Apellido, intentar deducir del correo o generar nombre genérico
        if not first_name and not last_name and email:
            d_first, d_last, d_full = self._deduce_name_from_email(email, is_lead=is_lead_source)
            first_name = d_first
            last_name = d_last
            full_name = d_full
        else:
            full_name = f"{first_name} {last_name}".strip()
            if full_name and full_name == full_name.lower():
                full_name = full_name.title()
            if not full_name:
                full_name = f"Lead {email}" if (is_lead_source and email) else (email or bo_client_id)

        commune_info = self.env['oulalab.bo.commune.map'].resolve_commune(bo_commune)
        dt_alta, hora_alta = parse_bo_iso_datetime(created_at_str)
        chile = self.env.ref('base.cl', raise_if_not_found=False)

        # Identidad exacta (ID BO o email). Solo una fila sin email ni ID conocido
        # sigue buscando por teléfono/nombre, y nunca sobre empresas ni usuarios
        # internos. Sin coincidencia exacta se crea un contacto nuevo y, si hay
        # uno parecido, la línea queda en revisión.
        partner, protected = self._find_bo_customer_partner(email=email, bo_client_id=bo_client_id)
        review_notes = []
        linked_partner = False
        if not partner and not email:
            legacy = self._find_bo_partner(phone=phone_raw, name=full_name)
            if legacy and not legacy._is_bo_protected_partner():
                partner = legacy
        if not partner:
            if protected:
                # El email es de una empresa, de un usuario interno o de la compañía (id 1): no
                # se crea un contacto aparte. Un usuario interno es cuenta del equipo (Omitido);
                # una empresa queda como alerta por si es una clienta con correo corporativo.
                if protected.is_company and protected.id != 1:
                    return 'skipped', protected, (
                        f"El email {email} es de la empresa {protected.display_name} (id {protected.id}); "
                        "no se crea un contacto aparte. Revisar si es una clienta con correo corporativo."
                    )
                return 'skipped', protected, (
                    f"Cuenta interna ({email}): el email es de "
                    f"{protected.display_name} (id {protected.id}); no se crea un contacto aparte."
                )
            if email:
                linked, _note = self._bo_link_existing_partner(full_name, phone_raw, bo_client_id, email)
                if linked is not None and linked[0] == 'link':
                    # Misma persona con otro email: se vincula (ID y email de BO en sus campos
                    # x_bo_*; el email principal puesto a mano no se pisa). Queda en revisión.
                    partner = linked[1]
                    linked_partner = True
                    review_notes.append(
                        f"vinculado al contacto existente {partner.display_name} (id {partner.id}) "
                        f"por {linked[2]}, en vez de crear un duplicado"
                    )
                elif linked is not None:
                    return linked

        vals = {
            'is_oulalab_member': True,
            'x_bo_active': bo_active,
            'x_bo_client_email': email or False,
            'x_bo_client_name': first_name or False,
            'x_bo_client_last_name': last_name or False,
            'x_bo_client_mobile': phone_raw or False,
            'x_bo_client_commune_id': bo_commune or False,
            'x_bo_last_sync_at': fields.Datetime.now(),
            'x_studio_bo_active': bo_active,
            'x_studio_bo_client_email': email or False,
            'x_studio_bo_client_name': first_name or False,
            'x_studio_bo_client_last_name': last_name or False,
            'x_studio_bo_client_mobile': phone_raw or False,
            'x_studio_client_comuna_id': bo_commune or False,
        }
        if bo_client_id:
            vals['x_bo_client_id'] = bo_client_id
            vals['x_studio_bo_client_id'] = bo_client_id
        if dt_alta:
            vals['x_bo_created_at'] = dt_alta
            vals['x_studio_fecha_de_alta'] = dt_alta.date()
            vals['x_studio_fecha_y_hora_de_alta'] = dt_alta
            vals['x_studio_hora_de_alta'] = hora_alta
            vals['x_studio_time_id_code'] = dt_alta.strftime('%Y%m%d%H%M%S')
        if commune_info['city']:
            vals['city'] = commune_info['city']
        if commune_info['state_id']:
            vals['state_id'] = commune_info['state_id']
        if app_address:
            vals['street'] = app_address

        if partner:
            # El email principal solo se completa, o sigue a BO cuando venía de BO.
            # Un email puesto a mano (p. ej. el corporativo) no se pisa: el de BO
            # queda en x_bo_client_email / x_studio_bo_client_email.
            current_email = (partner.email or '').strip().lower()
            previous_bo_email = ''
            if 'x_studio_bo_client_email' in partner._fields:
                previous_bo_email = (partner.x_studio_bo_client_email or '').strip().lower()
            if linked_partner:
                # Vínculo por nombre/teléfono: la cuenta BO es otra (otro email). Se guardan el
                # ID y el email de BO en los campos x_bo_*, sin tocar el email ni la dirección.
                for key in ('street', 'city', 'state_id'):
                    if partner[key]:
                        vals.pop(key, None)
            elif email and (not current_email or current_email == previous_bo_email):
                vals['email'] = email
            # Si el contacto tenía nombre genérico o igual al correo y ahora tenemos nombre/apellido real, actualizarlo
            if full_name and not full_name.lower().startswith('lead ') and '@' not in full_name:
                if not partner.name or '@' in partner.name or partner.name.lower().startswith('lead '):
                    vals['name'] = full_name
            if is_valid_phone(phone_raw) and not is_valid_phone(partner.phone):
                vals['phone'] = phone_raw
            if not partner.country_id and chile:
                vals['country_id'] = chile.id
            filtered_vals = self._filter_existing_fields(vals)
            if not dry_run:
                partner.write(filtered_vals)
            msg = f"Cliente actualizado ({email or full_name})"
            if review_notes:
                msg += f" | {BO_REVIEW_HINT} " + '; '.join(review_notes)
            return 'updated', partner, msg

        create_vals = {
            'name': full_name,
            'company_type': 'person',
            'is_company': False,
            'customer_rank': 1,
            'email': email or False,
            'phone': phone_raw if is_valid_phone(phone_raw) else False,
            'country_id': chile.id if chile else False,
            'lang': 'es_CL',
            'tz': 'America/Santiago',
            **vals,
        }
        filtered_vals = self._filter_existing_fields(create_vals)
        if not dry_run:
            partner = self.create(filtered_vals)
        msg = f"Cliente creado ({email or full_name})"
        if review_notes:
            msg += f" | {BO_REVIEW_HINT} " + '; '.join(review_notes)
        return 'created', partner, msg
