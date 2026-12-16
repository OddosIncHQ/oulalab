import logging

from odoo import api, fields, models

from .bo_sync_rules import (
    BO_MIGRATION_DATE,
    BO_SKIP_UNCHANGED_ENTITIES,
    bo_parse_instant,
    bo_record_key,
    bo_row_before_migration,
    bo_row_hash,
)

_logger = logging.getLogger(__name__)

PARAM_MIGRATION_DATE = 'oulalab_bo_sync.migration_date'
PARAM_SKIP_UNCHANGED = 'oulalab_bo_sync.skip_unchanged'
OFF_VALUES = ('', '0', 'false', 'no', 'off')


class OulalabBoSyncFingerprint(models.Model):
    """Huella del último contenido de cada registro BO que se aplicó en Odoo.

    Si al día siguiente BO trae el mismo registro sin cambios, la carga diaria no lo vuelve
    a revisar (no entra al lote). Si cambió algo, se revisa como siempre. Cada versión
    nueva del módulo vuelve a revisar todo una vez (la versión es parte de la huella).
    """
    _name = 'oulalab.bo.sync.fingerprint'
    _description = 'Huella de registro BO aplicado (sin cambios no se vuelve a revisar)'
    _rec_name = 'record_key'
    _order = 'applied_at desc, id desc'

    entity_type = fields.Char(string='Entidad BO', required=True, index=True, readonly=True)
    record_key = fields.Char(string='Registro BO', required=True, index=True, readonly=True)
    row_hash = fields.Char(string='Huella', required=True, readonly=True)
    applied_at = fields.Datetime(string='Aplicado', readonly=True)
    res_model = fields.Char(string='Modelo en Odoo', readonly=True)
    res_id = fields.Integer(string='ID en Odoo', readonly=True)
    batch_id = fields.Many2one('oulalab.bo.staging.batch', string='Lote', ondelete='set null', readonly=True)

    @api.model
    def _salt(self):
        module = self.env['ir.module.module'].sudo().search([('name', '=', 'oulalab_bo_sync')], limit=1)
        return module.latest_version or ''

    @api.model
    def _migration_cutoff(self):
        """Instante UTC de la migración (parámetro oulalab_bo_sync.migration_date; '0' lo apaga)."""
        value = self.env['ir.config_parameter'].sudo().get_param(PARAM_MIGRATION_DATE, BO_MIGRATION_DATE)
        if str(value or '').strip().lower() in OFF_VALUES:
            return None
        return bo_parse_instant(str(value).strip())

    @api.model
    def _skip_unchanged_enabled(self):
        value = self.env['ir.config_parameter'].sudo().get_param(PARAM_SKIP_UNCHANGED, '1')
        return str(value or '').strip().lower() not in OFF_VALUES

    @api.model
    def filter_pre_migration(self, entity, indexed_rows):
        """(filas que siguen, omitidas) quitando las anteriores a la migración que ya no están vigentes."""
        cutoff = self._migration_cutoff()
        if not cutoff:
            return indexed_rows, 0
        kept = [(idx, row) for idx, row in indexed_rows if not bo_row_before_migration(entity, row, cutoff)]
        return kept, len(indexed_rows) - len(kept)

    @api.model
    def filter_unchanged(self, entity, indexed_rows):
        """(filas que siguen, omitidas) quitando las que ya se aplicaron y no cambiaron en BO.

        No se omite una fila si su clave se repite en el archivo (el orden de aplicación
        importa) ni si el registro de Odoo al que se aplicó ya no existe.
        """
        if entity not in BO_SKIP_UNCHANGED_ENTITIES or not self._skip_unchanged_enabled():
            return indexed_rows, 0
        keys = {}
        for idx, row in indexed_rows:
            key = bo_record_key(entity, row)
            if key:
                keys.setdefault(key, []).append(idx)
        unique = {key for key, idxs in keys.items() if len(idxs) == 1}
        if not unique:
            return indexed_rows, 0
        stored = {
            fp.record_key: fp
            for fp in self.search([('entity_type', '=', entity), ('record_key', 'in', list(unique))])
        }
        salt = self._salt()
        kept, skipped = [], 0
        for idx, row in indexed_rows:
            fp = stored.get(bo_record_key(entity, row))
            if fp and fp.record_key in unique and fp.row_hash == bo_row_hash(entity, row, salt) and self._target_exists(fp):
                skipped += 1
                continue
            kept.append((idx, row))
        return kept, skipped

    @api.model
    def _target_exists(self, fp):
        if not (fp.res_model and fp.res_id):
            return True
        if fp.res_model not in self.env:
            return False
        return bool(self.env[fp.res_model].sudo().browse(fp.res_id).exists())

    @api.model
    def remember(self, entity, row, res_model=False, res_id=0, batch=False):
        """Guarda la huella de una fila recién aplicada en Odoo."""
        if entity not in BO_SKIP_UNCHANGED_ENTITIES:
            return False
        key = bo_record_key(entity, row)
        if not key:
            return False
        vals = {
            'row_hash': bo_row_hash(entity, row, self._salt()),
            'applied_at': fields.Datetime.now(),
            'res_model': res_model or False,
            'res_id': res_id or 0,
            'batch_id': batch.id if batch else False,
        }
        fp = self.search([('entity_type', '=', entity), ('record_key', '=', key)], limit=1)
        if fp:
            fp.write(vals)
        else:
            fp = self.create(dict(vals, entity_type=entity, record_key=key))
        return fp
