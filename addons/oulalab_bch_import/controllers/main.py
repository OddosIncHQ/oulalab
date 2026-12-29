import hmac

from odoo import http
from odoo.http import request

TOKEN_PARAM = "oulalab_bch.import_token"


class OulalabBchImportController(http.Controller):
    """Endpoints para que el panel del navegador empuje movimientos de
    Banco de Chile a Odoo.

    Dos vías:

    * /oulalab/bch/import  (auth='user'): para un panel que corra en una
      pestaña con la sesión de Odoo iniciada (misma cookie, mismo origen).

    * /oulalab/bch/push    (auth='public' + token): para un userscript que
      corre en la página del banco (otro origen). Como la cookie de sesión de
      Odoo no viaja en un POST cross-site (SameSite), se autentica con un
      token secreto guardado en el parámetro del sistema ``oulalab_bch.import_token``.
      No se guardan credenciales del banco en ningún lado.
    """

    def _check_token(self, token):
        expected = request.env["ir.config_parameter"].sudo().get_param(TOKEN_PARAM)
        if not expected or not token:
            return False
        return hmac.compare_digest(str(token), str(expected))

    @http.route(
        "/oulalab/bch/import",
        type="json",
        auth="user",
        methods=["POST"],
        csrf=False,
    )
    def bch_import(self, movements=None, journal_code="BCH", **kwargs):
        if movements is None:
            movements = kwargs.get("movements") or []
        if not isinstance(movements, (list, tuple)):
            return {"error": "El parámetro 'movements' debe ser una lista."}
        return request.env["account.bank.statement.line"].import_bch_movements(
            list(movements), journal_code=journal_code
        )

    @http.route(
        "/oulalab/bch/push",
        type="json",
        auth="public",
        methods=["POST"],
        csrf=False,
    )
    def bch_push(self, movements=None, journal_code="BCH", token=None, **kwargs):
        if not self._check_token(token or kwargs.get("token")):
            return {"error": "Token inválido o no configurado."}
        if movements is None:
            movements = kwargs.get("movements") or []
        if not isinstance(movements, (list, tuple)):
            return {"error": "El parámetro 'movements' debe ser una lista."}
        return request.env["account.bank.statement.line"].sudo().import_bch_movements(
            list(movements), journal_code=journal_code
        )
