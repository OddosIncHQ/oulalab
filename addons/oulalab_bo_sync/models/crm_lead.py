from datetime import timedelta

from odoo import api, fields, models
from .res_partner import parse_bo_iso_datetime, is_valid_phone


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    x_bo_last_sync_at = fields.Datetime(string='Última Sincronización BO', readonly=True, copy=False)
    x_bo_unpaid_followup = fields.Boolean(
        string='Seguimiento Pago Pendiente BO', default=False, copy=False,
        help='Lead generado automáticamente por un intento de suscripción BO que quedó sin pago.')
    x_bo_unpaid_payment_ref = fields.Char(
        string='Ref. Pago Pendiente BO', readonly=True, copy=False)

    @api.model
    def _filter_existing_fields(self, vals):
        return {k: v for k, v in vals.items() if k in self._fields}

    @api.model
    def _bo_unpaid_followup_user(self):
        """Usuario responsable de los seguimientos de pago pendiente.
        Orden: parámetro de sistema -> admin -> usuario actual."""
        param = self.env['ir.config_parameter'].sudo().get_param(
            'oulalab_bo_sync.unpaid_followup_user_id')
        if param and str(param).isdigit():
            user = self.env['res.users'].browse(int(param)).exists()
            if user and user.active:
                return user
        admin = self.env.ref('base.user_admin', raise_if_not_found=False)
        if admin and admin.active:
            return admin
        return self.env.user

    @api.model
    def _register_bo_unpaid_subscription(self, partner=None, client_name='', email='',
                                         phone='', plan_code='', amount_clp=0.0,
                                         ref_raw='', pay_id='', status_raw='',
                                         sub_uuid='', mp_op_id='', dry_run=False):
        """Registra (o proyecta) la gestión comercial de un intento de suscripción
        BO que quedó SIN pago y sin contrato OULAPLAN.

        Devuelve (ok, lead):
          - (False, browse()) si no corresponde (pago no pendiente, puntual/BTL,
            cuenta de prueba): el llamador mantiene el 'skipped'.
          - (True, browse()) en dry_run cuando sí correspondería (proyección).
          - (True, lead) en ejecución real, con el lead creado/actualizado en la
            etapa 'Suscripción sin Pago', una actividad de seguimiento agendada y un
            borrador de correo en el chatter del contacto.
        """
        UNPAID = ('pending', 'failed', 'abandoned')
        if status_raw not in UNPAID:
            return False, self.browse()
        # Solo intentos de suscripción (checkout de plan o recurrente); no BTL puntual.
        if not (sub_uuid or mp_op_id):
            return False, self.browse()
        # Descartar cuentas de prueba/internas.
        Partner = self.env['res.partner']
        test_email = (partner.email if partner else '') or email or ''
        if self.env['sale.order']._has_suspicious_test_signals(
                client_name=client_name, email=test_email,
                plan_code=plan_code, bo_sub_id=sub_uuid or ''):
            return False, self.browse()

        if dry_run:
            return True, self.browse()

        # Resolver / crear el contacto.
        if not partner:
            partner = Partner._find_bo_partner(email=email, name=client_name)
        if not partner:
            chile = self.env.ref('base.cl', raise_if_not_found=False)
            partner = Partner.create({
                'name': client_name or email,
                'email': email or False,
                'company_type': 'person',
                'is_oulalab_member': True,
                'country_id': chile.id if chile else False,
            })

        stage = self.env.ref(
            'oulalab_bo_sync.crm_stage_subscription_unpaid', raise_if_not_found=False)
        now_dt = fields.Datetime.now()

        # Idempotencia: un lead de seguimiento abierto por contacto.
        lead = self.search([
            ('partner_id', '=', partner.id),
            ('x_bo_unpaid_followup', '=', True),
        ], order='id desc', limit=1)

        detail = (f"Intento de suscripción BO sin pago. Estado: {status_raw} | "
                  f"Plan: {plan_code or 'N/A'} | Monto: {amount_clp:,.0f} CLP | "
                  f"Pago: {pay_id or 'N/A'} | Ref: {ref_raw or 'N/A'}")

        if lead:
            lead.write(self._filter_existing_fields({
                'x_bo_last_sync_at': now_dt,
                'x_bo_unpaid_payment_ref': ref_raw or lead.x_bo_unpaid_payment_ref,
            }))
            lead.message_post(body=f"<b>Nuevo intento de pago pendiente desde BO.</b><br/>{detail}")
        else:
            vals = {
                'name': f"Suscripción sin pago — {client_name or (partner.name or 'Cliente')}",
                'type': 'opportunity',
                'contact_name': client_name or partner.name,
                'email_from': partner.email or email or False,
                'partner_id': partner.id,
                'x_bo_unpaid_followup': True,
                'x_bo_unpaid_payment_ref': ref_raw or False,
                'x_bo_last_sync_at': now_dt,
                'description': detail,
            }
            if phone and is_valid_phone(phone):
                vals['phone'] = phone
            if amount_clp and amount_clp > 0:
                vals['expected_revenue'] = amount_clp
            if stage:
                vals['stage_id'] = stage.id
            lead = self.create(self._filter_existing_fields(vals))

        # Asegurar la etapa correcta aunque el lead ya existiera en otra.
        if stage and lead.stage_id != stage:
            lead.write({'stage_id': stage.id})

        # Agendar la actividad de seguimiento (idempotente) asignada al responsable.
        act_type = self.env.ref('mail.mail_activity_data_email', raise_if_not_found=False)
        has_open_act = bool(lead.activity_ids.filtered(
            lambda a: a.activity_type_id == act_type)) if act_type else bool(lead.activity_ids)
        if not has_open_act:
            user = self._bo_unpaid_followup_user()
            try:
                lead.activity_schedule(
                    'mail.mail_activity_data_email',
                    summary=f"Recuperar pago pendiente — {plan_code or 'suscripción'}",
                    note=detail,
                    user_id=user.id,
                    date_deadline=fields.Date.context_today(self) + timedelta(days=2),
                )
            except Exception:
                # Si el tipo de actividad no está disponible, no bloquear el registro.
                pass

        # Dejar el borrador de correo de seguimiento en el chatter para revisión/envío.
        template = self.env.ref(
            'oulalab_bo_sync.mail_template_bo_unpaid_followup', raise_if_not_found=False)
        if template:
            try:
                subject, body = template._render_field('subject', [lead.id]).get(lead.id), \
                    template._render_field('body_html', [lead.id]).get(lead.id)
                lead.message_post(
                    body=(f"<b>BORRADOR de correo de seguimiento (revisar antes de enviar)</b>"
                          f"<br/><i>Asunto:</i> {subject}<br/>{body}"),
                    subtype_xmlid='mail.mt_note',
                )
            except Exception:
                pass

        return True, lead

    @api.model
    def _get_or_create_tags(self, tag_names):
        Tag = self.env['crm.tag']
        tag_ids = []
        for raw_name in tag_names:
            name = (raw_name or '').strip()
            if not name:
                continue
            tag = Tag.search([('name', '=ilike', name)], limit=1)
            if not tag:
                tag = Tag.create({'name': name})
            tag_ids.append(tag.id)
        return tag_ids

    @api.model
    def _get_or_create_utm_source(self, source_name):
        name = (source_name or '').strip()
        if not name:
            return False
        Source = self.env['utm.source']
        src = Source.search([('name', '=ilike', name)], limit=1)
        if not src:
            src = Source.create({'name': name})
        return src.id

    @api.model
    def upsert_from_bo_lead(self, row, auto_create_partner=False, dry_run=False):
        name_raw = (row.get('Nombre') or '').strip()
        email = (row.get('Email') or '').strip().lower()
        phone_raw = (row.get('Teléfono') or '').strip()
        bo_commune = (row.get('Comuna') or '').strip()
        origin_raw = (row.get('Origen') or '').strip()
        status_raw = (row.get('Estado') or 'new').strip()
        created_at_str = (row.get('Fecha de alta') or '').strip()

        if not email and not name_raw:
            return 'skipped', self.browse(), 'Fila de lead sin email ni nombre.'

        commune_info = self.env['oulalab.bo.commune.map'].resolve_commune(bo_commune)
        stage = self.env['oulalab.bo.stage.map'].resolve_stage(
            status_raw, in_coverage=commune_info['in_coverage']
        )
        dt_alta, _ = parse_bo_iso_datetime(created_at_str)
        chile = self.env.ref('base.cl', raise_if_not_found=False)

        Partner = self.env['res.partner']
        if not name_raw and email:
            _, _, deduced_full = Partner._deduce_name_from_email(email, is_lead=True)
            name_raw = deduced_full
        elif not name_raw:
            lead_id_tok = (row.get('ID') or row.get('Id') or '').strip()
            name_raw = f"Lead {lead_id_tok}" if lead_id_tok else 'Lead BO'

        # Más abajo se sincronizan datos BO sobre este contacto, así que se usa la
        # identidad exacta por email (ver res.partner._find_bo_customer_partner).
        # Sin email se mantiene la búsqueda por teléfono/nombre, salvo empresas y
        # usuarios internos.
        partner, _protected = Partner._find_bo_customer_partner(email=email)
        if not partner and not email:
            legacy = Partner._find_bo_partner(phone=phone_raw, name=name_raw)
            if legacy and not legacy._is_bo_protected_partner():
                partner = legacy
        if not partner and auto_create_partner and not dry_run:
            _, partner, _ = Partner.upsert_from_bo_customer(
                {
                    'ID': (row.get('ID') or row.get('Id') or '').strip(),
                    'Nombre': name_raw,
                    'Email': email,
                    'Teléfono': phone_raw,
                    'Comuna': bo_commune,
                    'Activo': 'False',
                    'Fecha de alta': created_at_str,
                },
                dry_run=False,
                is_lead_source=True,
            )
        elif partner and not dry_run:
            # Sincronizar campos BO Client también sobre el contacto existente
            Partner.upsert_from_bo_customer(
                {
                    'ID': (row.get('ID') or row.get('Id') or '').strip(),
                    'Nombre': name_raw,
                    'Email': email,
                    'Teléfono': phone_raw,
                    'Comuna': bo_commune,
                    'Activo': 'True' if partner.x_bo_active else 'False',
                    'Fecha de alta': created_at_str,
                },
                dry_run=False,
                is_lead_source=True,
            )

        lead = self.browse()
        if email:
            lead = self.search(
                ['|', ('email_normalized', '=', email), ('email_from', '=ilike', email)],
                order='id desc',
                limit=1,
            )
        if not lead and partner:
            lead = self.search([('partner_id', '=', partner.id)], order='id desc', limit=1)

        tag_ids = self._get_or_create_tags([origin_raw, status_raw]) if not dry_run else []
        source_id = self._get_or_create_utm_source(origin_raw) if not dry_run else False

        vals = {
            'contact_name': name_raw or False,
            'email_from': email or False,
            'city': commune_info['city'],
            'x_studio_tipo_de_lead': origin_raw or 'BackOffice',
            'x_studio_fecha_ultima_actualizacion_1': fields.Date.context_today(self),
            'x_bo_last_sync_at': fields.Datetime.now(),
        }
        if is_valid_phone(phone_raw):
            vals['phone'] = phone_raw
        if partner:
            vals['partner_id'] = partner.id
        if commune_info['state_id']:
            vals['state_id'] = commune_info['state_id']
        if dt_alta:
            vals['x_studio_fecha_de_contacto'] = dt_alta.date()
        if source_id:
            vals['source_id'] = source_id
        if tag_ids:
            vals['tag_ids'] = [(4, tid) for tid in tag_ids]

        if lead:
            if stage and lead.stage_id.name in (False, 'Prospectos', 'Nuevo', 'New'):
                vals['stage_id'] = stage.id
            filtered_vals = self._filter_existing_fields(vals)
            if not dry_run:
                lead.write(filtered_vals)
            return 'updated', lead, f"Lead actualizado ({email or name_raw})"

        create_vals = {
            'name': name_raw or email,
            'type': 'opportunity',
            'country_id': chile.id if chile else False,
            'stage_id': stage.id if stage else False,
            **vals,
        }
        filtered_vals = self._filter_existing_fields(create_vals)
        if not dry_run:
            lead = self.create(filtered_vals)
        return 'created', lead, f"Lead creado ({email or name_raw})"
