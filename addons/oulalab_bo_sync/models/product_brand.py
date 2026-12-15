"""Homologación del campo Marca (``x_studio_marca``) de las prendas.

BO envía las marcas en MAYÚSCULAS ("BIMBA Y LOLA") y en Odoo había otras formas
("Bimba Y Lola", "Bimba y Lola"). Como el campo es de texto, cada forma quedaba como
una marca distinta en filtros, agrupaciones y reportes. Toda escritura del campo
(sincronización, pantalla, importaciones) pasa por aquí y queda en una sola forma:

* Nombre propio: cada palabra con la primera letra en mayúscula y el resto en
  minúscula ("Bimba Y Lola", "Alma En Pena", "Saint Malé").
* Siglas en mayúsculas: las del parámetro del sistema ``oulalab_bo_sync.marca_siglas``
  (separadas por coma), las palabras que mezclan letras y números ("MM6") y las
  iniciales con punto ("A.P.C.").
* Las variantes de una misma marca (mayúsculas, tildes, puntuación, "&"/"and"/"et")
  se unifican con la marca del catálogo de BO o, si no está ahí, con la forma que
  ya usan más prendas.
"""
import logging
import re
import unicodedata
from collections import defaultdict

from odoo import _, api, models
from odoo.exceptions import AccessError

_logger = logging.getLogger(__name__)

SIGLAS_PARAM = 'oulalab_bo_sync.marca_siglas'
SIGLAS_DEFAULT = 'IQ,DKNY,BCBG,CH,COS,DVF,MNG,MSGM,ASOS,MCM,APC'
BRAND_FIELD = 'x_studio_marca'

_SEPARATORS = re.compile(r"(\s+|[-&/+])")
_DOTTED_INITIALS = re.compile(r"^(?:[^\W\d_]\.){2,}$")
_APOSTROPHE_PREFIX = re.compile(r"^([^\W\d_])(['’])([^\W\d_].*)$")
_STRIP = '.,;:!?()[]{}"\'’'


def brand_key(name):
    """Clave para comparar marcas: sin tildes, mayúsculas ni puntuación; & = and = et."""
    text = unicodedata.normalize('NFKD', str(name or ''))
    text = ''.join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    text = text.replace('&', ' and ')
    words = re.sub(r'[^0-9a-z]+', ' ', text).split()
    return ' '.join('and' if word == 'et' else word for word in words)


def _format_word(word, siglas):
    core = word.strip(_STRIP)
    if not core:
        return word
    if core.casefold() in siglas or _DOTTED_INITIALS.match(word):
        return word.upper()
    if any(ch.isdigit() for ch in core) and any(ch.isalpha() for ch in core):
        return word.upper()
    match = _APOSTROPHE_PREFIX.match(word)
    if match:  # D'Artagnan, O'Neill
        rest = match.group(3)
        return match.group(1).upper() + match.group(2) + rest[:1].upper() + rest[1:].lower()
    first = next((i for i, ch in enumerate(word) if ch.isalnum()), None)
    if first is None:
        return word
    return word[:first] + word[first].upper() + word[first + 1:].lower()


def format_brand(name, siglas=()):
    """Nombre propio por palabra (también tras "-", "&", "/" y "+"), respetando las siglas."""
    text = ' '.join(str(name or '').split())
    if not text:
        return ''
    siglas = {sigla.casefold() for sigla in siglas}
    return ''.join(
        part if _SEPARATORS.fullmatch(part) else _format_word(part, siglas)
        for part in _SEPARATORS.split(text)
    )


class ResPartnerBrand(models.Model):
    _inherit = 'res.partner'

    @api.model
    def _oulalab_find_bo_brand(self, name):
        """Marca del catálogo de BO (contacto con UUID de marca) equivalente a ``name``."""
        key = brand_key(name)
        if not key or 'x_bo_brand_uuid' not in self._fields:
            return self.browse()
        brands = self.with_context(active_test=False).search(
            [('x_bo_brand_uuid', '!=', False)], order='active desc, id'
        )
        return brands.filtered(lambda partner: brand_key(partner.name) == key)[:1]


class ProductTemplateBrand(models.Model):
    _inherit = 'product.template'

    @api.model
    def _oulalab_brand_siglas(self):
        raw = self.env['ir.config_parameter'].sudo().get_param(SIGLAS_PARAM, SIGLAS_DEFAULT)
        return {sigla.strip() for sigla in (raw or '').split(',') if sigla.strip()}

    @api.model
    def _oulalab_known_brands(self):
        """Formas de marca ya usadas en prendas, de la más usada a la menos usada."""
        if BRAND_FIELD not in self._fields:
            return []
        groups = self.sudo().with_context(active_test=False)._read_group(
            [(BRAND_FIELD, '!=', False)], [BRAND_FIELD], ['__count']
        )
        return [value for value, _count in sorted(groups, key=lambda group: -group[1])]

    @api.model
    def _oulalab_canonical_brand(self, name):
        """Forma única de una marca: la del catálogo de BO o la que ya usan otras prendas."""
        text = ' '.join(str(name or '').split())
        if not text:
            return text
        key = brand_key(text)
        source = text
        bo_brand = self.env['res.partner'].sudo()._oulalab_find_bo_brand(text)
        if bo_brand:
            source = bo_brand.name
        else:
            known = [value for value in self._oulalab_known_brands() if brand_key(value) == key]
            if known:
                source = known[0]
        return format_brand(source, self._oulalab_brand_siglas())

    @api.model_create_multi
    def create(self, vals_list):
        if BRAND_FIELD in self._fields:
            vals_list = [
                dict(vals, **{BRAND_FIELD: self._oulalab_canonical_brand(vals[BRAND_FIELD])})
                if isinstance(vals.get(BRAND_FIELD), str) and vals[BRAND_FIELD].strip() else vals
                for vals in vals_list
            ]
        return super().create(vals_list)

    def write(self, vals):
        value = vals.get(BRAND_FIELD)
        if isinstance(value, str) and value.strip() and BRAND_FIELD in self._fields:
            vals = dict(vals, **{BRAND_FIELD: self._oulalab_canonical_brand(value)})
        return super().write(vals)

    @api.model
    def action_oulalab_homologar_marcas(self):
        """Reescribe la marca de todas las prendas con la regla vigente.

        Sirve para aplicar un cambio en el parámetro de siglas a las prendas que ya
        existen. No encola actualizaciones hacia BO: solo cambia cómo se escribe la
        marca en Odoo. Devuelve {forma anterior: (forma nueva, n.º de prendas)}.
        """
        if not self.env.is_superuser() and not self.env.user.has_group('base.group_system'):
            raise AccessError(_("Solo un administrador puede homologar las marcas."))
        if BRAND_FIELD not in self._fields:
            return {}
        Template = self.sudo().with_context(
            active_test=False, skip_bo_outbound=True, tracking_disable=True
        )
        by_value = defaultdict(list)
        for row in Template.search_read([(BRAND_FIELD, '!=', False)], [BRAND_FIELD]):
            by_value[row[BRAND_FIELD]].append(row['id'])
        # Se calcula la forma final de todas antes de escribir, para comparar cada
        # marca contra los valores originales y no contra los ya corregidos.
        targets = {value: Template._oulalab_canonical_brand(value) for value in by_value}
        changes = {}
        for value, ids in by_value.items():
            new_value = targets[value]
            if new_value and new_value != value:
                Template.browse(ids).write({BRAND_FIELD: new_value})
                changes[value] = (new_value, len(ids))
                _logger.info("oulalab_bo_sync: marca %r -> %r en %s prenda(s)", value, new_value, len(ids))
        _logger.info(
            "oulalab_bo_sync: marcas homologadas, %s prenda(s) cambiadas",
            sum(count for _new, count in changes.values()),
        )
        return changes
