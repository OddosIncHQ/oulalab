from odoo import Command, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        posted._oulalab_set_folio_correlativo()
        return posted

    def _oulalab_set_folio_correlativo(self):
        """Marca el 'Folio Correlativo' (x_studio_folio_correlativo) de los
        documentos de venta recién publicados que no lo tienen, según el rango de
        su folio.

        Usa los mismos rangos que el importador del SII (parámetro del sistema
        'oulalab_buk_sii_import.correlativos_<tipo>' o CORRELATIVOS_DEFAULT; hoy
        solo boletas 39). Nunca cambia una etiqueta ya puesta.
        """
        if 'x_studio_folio_correlativo' not in self._fields:
            return
        svc = self.env['sii.import.service']
        for move in self:
            if move.move_type not in ('out_invoice', 'out_refund') or move.x_studio_folio_correlativo:
                continue
            code = move.l10n_latam_document_type_id.code
            numero = move.l10n_latam_document_number or move.name
            if not code or not numero or numero == '/':
                continue
            tag = svc.get_correlativo_tag(code, numero)
            if tag:
                move.x_studio_folio_correlativo = [Command.set(tag.ids)]
