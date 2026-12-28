import re
from collections import Counter

from odoo import api, fields, models, _
from odoo.exceptions import UserError


def _norm(text):
    """Normaliza una glosa para comparar: minúsculas y espacios colapsados."""
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


class AccountBankStatementLine(models.Model):
    _inherit = "account.bank.statement.line"

    x_bch_import_ref = fields.Char(
        string="Ref. Importación BCH",
        index=True,
        copy=False,
        help="Identificador externo del movimiento (p. ej. Nº de documento del "
             "banco) usado para evitar duplicados en la importación desde el "
             "panel de Banco de Chile.",
    )

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------
    @api.model
    def import_bch_movements(self, movements, journal_code="BCH"):
        """Crea líneas de extracto desde el panel de Banco de Chile, sin duplicar.

        :param movements: lista de dicts. Cada uno acepta:
            - date / fecha: 'YYYY-MM-DD' o 'DD/MM/YYYY'
            - amount: float con signo (+ abono / - cargo). Alternativa:
              cargo/cargos y abono/abonos por separado (positivos).
            - payment_ref / description / desc / glosa: glosa del movimiento
            - external_id / nro_docto / doc (opcional): id único del banco.
              Si viene, es la clave de dedupe (recomendado y exacto).
        :param journal_code: código del diario bancario (por defecto 'BCH').
        :return: dict con resumen:
            {journal_id, journal_code, created (ids), created_count,
             created_lines (list), skipped, errors}

        Dedupe:
          * Con external_id: no se crea si ya existe una línea con ese ref en
            el diario. Idempotente de forma exacta.
          * Sin external_id: se deduplica por (fecha, monto) contando cuántas
            líneas con ese día y monto ya existen en el diario, y creando sólo
            el excedente. Se usa (fecha, monto) y NO la glosa a propósito: así
            un movimiento reetiquetado en Odoo (p. ej. "Compra de Dólares" vs
            "Cambios y Comercio Exterior") no se duplica. Para que sea exacto,
            el panel debe enviar el SET COMPLETO de la ventana (p. ej. el día o
            los últimos N días), no sólo los nuevos.
        """
        journal = self.env["account.journal"].search(
            [("code", "=", journal_code), ("type", "=", "bank")], limit=1
        )
        if not journal:
            raise UserError(
                _("No se encontró un diario bancario con código '%s'.") % journal_code
            )

        # Asegura el contexto de compañía del diario (importante cuando se llama
        # vía endpoint público con sudo, sin compañía del usuario).
        self = self.with_company(journal.company_id)

        rows, errors = [], []
        for i, mov in enumerate(movements or []):
            try:
                rows.append(self._bch_normalize_row(mov))
            except Exception as exc:  # noqa: BLE001 - devolvemos el error por fila
                errors.append({"index": i, "error": str(exc), "mov": mov})

        created = self.browse()
        skipped = 0

        # 1) Dedupe por external_id explícito
        pending = []
        for row in rows:
            if row["external_id"]:
                exists = self.search_count([
                    ("journal_id", "=", journal.id),
                    ("x_bch_import_ref", "=", row["external_id"]),
                ])
                if exists:
                    skipped += 1
                    continue
                created |= self.create(self._bch_line_vals(journal, row))
            else:
                pending.append(row)

        # 2) Dedupe por (fecha, monto) contando existentes. No se usa la glosa
        #    en la clave: así un movimiento reetiquetado en Odoo no se duplica.
        groups = {}
        for row in pending:
            key = (row["date"], round(row["amount"]))
            groups.setdefault(key, []).append(row)

        for (date, amount), group in groups.items():
            already = self.search_count([
                ("journal_id", "=", journal.id),
                ("date", "=", date),
                ("amount", "=", amount),
            ])
            to_create = max(0, len(group) - already)
            for row in group[:to_create]:
                created |= self.create(self._bch_line_vals(journal, row))
            skipped += len(group) - to_create

        return {
            "journal_id": journal.id,
            "journal_code": journal.code,
            "created": created.ids,
            "created_count": len(created),
            "created_lines": [
                {
                    "id": line.id,
                    "date": fields.Date.to_string(line.date),
                    "amount": line.amount,
                    "payment_ref": line.payment_ref,
                }
                for line in created
            ],
            "skipped": skipped,
            "errors": errors,
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    @api.model
    def _bch_normalize_row(self, mov):
        raw_date = mov.get("date") or mov.get("fecha")
        if not raw_date:
            raise ValueError("Falta la fecha ('date').")
        date = self._bch_parse_date(raw_date)

        if mov.get("amount") not in (None, ""):
            amount = float(mov["amount"])
        else:
            cargo = float(mov.get("cargo") or mov.get("cargos") or 0)
            abono = float(mov.get("abono") or mov.get("abonos") or 0)
            amount = abono - cargo
        if not amount:
            raise ValueError("Monto ausente o igual a 0.")

        desc = (
            mov.get("payment_ref")
            or mov.get("description")
            or mov.get("desc")
            or mov.get("glosa")
            or ""
        ).strip()
        if not desc:
            desc = "Movimiento Banco de Chile"

        external = (
            str(mov.get("external_id") or mov.get("nro_docto") or mov.get("doc") or "")
            .strip()
        ) or False

        return {
            "date": date,
            "amount": amount,
            "desc": desc,
            "desc_norm": _norm(desc),
            "external_id": external,
        }

    @api.model
    def _bch_parse_date(self, raw):
        raw = str(raw).strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}", raw):
            return raw[:10]
        match = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", raw)
        if match:
            day, month, year = match.groups()
            return "%s-%02d-%02d" % (year, int(month), int(day))
        raise ValueError("Formato de fecha no reconocido: %s" % raw)

    @api.model
    def _bch_line_vals(self, journal, row):
        vals = {
            "journal_id": journal.id,
            "date": row["date"],
            "payment_ref": row["desc"],
            "amount": row["amount"],
        }
        if row["external_id"]:
            vals["x_bch_import_ref"] = row["external_id"]
        return vals
