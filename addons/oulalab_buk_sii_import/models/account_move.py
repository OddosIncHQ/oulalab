from odoo import SUPERUSER_ID, Command, _, models

# Boletas (39 afecta, 41 exenta): el folio y la fecha los pone el portal de Mercado Pago al
# emitirlas, nunca la secuencia de Odoo.
BOLETAS = ('39', '41')


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        para_el_portal = self._oulalab_boletas_automaticas()
        if para_el_portal:
            para_el_portal._oulalab_dejar_para_el_portal()
        posted = super(AccountMove, self - para_el_portal)._post(soft=soft)
        posted._oulalab_set_folio_correlativo()
        return posted

    def _oulalab_boletas_automaticas(self):
        """Boletas que Odoo publicaría solo, con el número siguiente de su secuencia y la fecha
        de la renovación: las de la facturación automática de suscripciones (la acción
        programada corre como el usuario del sistema).

        Así quedaban publicados folios que no existían en el portal ni en el SII (dic-2026:
        BEL 017045 a 017048) y había que devolverlos a borrador a mano. Una boleta que ya trae
        su folio (la registra el panel o una persona) se publica igual que siempre.
        """
        if self.env.uid != SUPERUSER_ID and not self.env.context.get('recurring_automatic'):
            return self.browse()
        return self.filtered(lambda m: m.move_type == 'out_invoice'
                             and m.l10n_latam_document_type_id.code in BOLETAS
                             and not m.l10n_latam_document_number)

    def _oulalab_dejar_para_el_portal(self):
        """La boleta queda en borrador, sin folio ni fecha: su fecha es la del día en que se
        emite (la pone el panel al registrar el folio, u Odoo al publicarla a mano)."""
        for move in self:
            if move.invoice_date:
                move.invoice_date = False
            move.message_post(body=_(
                'Renovación automática: la boleta queda en borrador, sin folio ni fecha, hasta '
                'emitirla en el portal de Mercado Pago. Aparece en «Boletas por emitir».'))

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
