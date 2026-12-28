from odoo import http
from odoo.http import request


class OulalabBchImportController(http.Controller):
    """Endpoint para que el panel del navegador empuje movimientos de
    Banco de Chile a Odoo.

    El panel debe correr en una pestaña/extensión con la sesión de Odoo
    iniciada (auth='user'): así el CFO ya pasó el MFA del banco a mano y
    Odoo autentica con su propia sesión. No se guardan credenciales.
    """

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
