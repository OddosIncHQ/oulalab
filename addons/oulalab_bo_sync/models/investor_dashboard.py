from datetime import date
from dateutil.relativedelta import relativedelta
from markupsafe import Markup
from odoo import api, fields, models


class OulalabInvestorDashboard(models.Model):
    _name = 'oulalab.investor.dashboard'
    _description = 'OulaLab Investor Dashboard'
    _order = 'report_date desc, id desc'

    name = fields.Char(string='Título', default='Oulalab — Investor Dashboard', required=True)
    report_date = fields.Date(string='Fecha de Corte', default=fields.Date.context_today, required=True)
    company_id = fields.Many2one('res.company', string='Compañía', default=lambda self: self.env.company, required=True)

    # --- Targets editables ---
    target_active_subs = fields.Integer(string='Target Suscripciones Activas (E1)', default=78)
    target_arpu = fields.Float(string='Target ARPU (CLP)', default=119791.0)
    target_tcd = fields.Float(string='Target TCD (conv. diaria)', default=2.1)
    target_churn_rate = fields.Float(string='Target Churn Rate (%)', default=5.0)
    target_revenue_churn = fields.Float(string='Target Revenue Churn (CLP)', default=162773.0)
    target_ltv_cac = fields.Float(string='Target LTV/CAC', default=3.0)
    projection_months = fields.Integer(string='Meses Proyección (Proy. Dic)', default=6)

    # --- Parámetros Unit Economics ---
    cac_manual = fields.Float(string='CAC (CLP)', default=411971.0)
    cli_per_garment = fields.Float(string='Costo Logístico Inventario (CLI) p/ prenda', default=19788.97)

    # --- Conexión Contable P&L (account.move.line) ---
    use_accounting_pl = fields.Boolean(
        string='Calcular P&L desde Contabilidad (Asientos Publicados)',
        default=True,
        help='Si está activo, calcula cada línea del P&L usando las cuentas contables mapeadas abajo. Si una línea no tiene cuentas asignadas, usa el valor manual.',
    )
    pl_sub_revenue_account_ids = fields.Many2many(
        'account.account', 'oulalab_inv_pl_sub_rev_rel', 'dash_id', 'account_id',
        string='Cuentas: Ingresos Suscripciones (Opcional)',
    )
    pl_inventory_cost_account_ids = fields.Many2many(
        'account.account', 'oulalab_inv_pl_inv_cost_rel', 'dash_id', 'account_id',
        string='Cuentas: Costo Inventario',
    )
    pl_garment_sales_account_ids = fields.Many2many(
        'account.account', 'oulalab_inv_pl_garm_sale_rel', 'dash_id', 'account_id',
        string='Cuentas: Ingreso Venta Prendas',
    )
    pl_software_dev_account_ids = fields.Many2many(
        'account.account', 'oulalab_inv_pl_soft_dev_rel', 'dash_id', 'account_id',
        string='Cuentas: Desarrollo Software',
    )
    pl_logistics_ops_account_ids = fields.Many2many(
        'account.account', 'oulalab_inv_pl_log_ops_rel', 'dash_id', 'account_id',
        string='Cuentas: Gasto Logístico y Operaciones',
    )
    pl_opex_account_ids = fields.Many2many(
        'account.account', 'oulalab_inv_pl_opex_rel', 'dash_id', 'account_id',
        string='Cuentas: Gasto Operacional',
    )

    # --- Respaldo manual P&L ---
    pl_inventory_cost_month = fields.Float(string='P&L Costo Inventario (Mes)', default=-13681408.0)
    pl_inventory_cost_year = fields.Float(string='P&L Costo Inventario (Año Est.)', default=-13681408.0)
    pl_garment_sales_month = fields.Float(string='P&L Ingreso Venta Prendas (Mes)', default=15600000.0)
    pl_garment_sales_year = fields.Float(string='P&L Ingreso Venta Prendas (Año Est.)', default=31200000.0)
    pl_software_dev_month = fields.Float(string='P&L Desarrollo Software (Mes)', default=-20124413.0)
    pl_software_dev_year = fields.Float(string='P&L Desarrollo Software (Año Est.)', default=-51141902.0)
    pl_logistics_ops_month = fields.Float(string='P&L Gasto Logístico y Ops (Mes)', default=-6262934.0)
    pl_logistics_ops_year = fields.Float(string='P&L Gasto Logístico y Ops (Año Est.)', default=-12925868.0)
    pl_opex_month = fields.Float(string='P&L Gasto Operacional (Mes)', default=-22457541.0)
    pl_opex_year = fields.Float(string='P&L Gasto Operacional (Año Est.)', default=-134745246.0)

    # --- KPIs calculados en vivo ---
    active_subs_count = fields.Integer(string='Suscripciones Activas', compute='_compute_dashboard_metrics')
    leads_in_progress = fields.Integer(string='En Seguimiento (CRM)', compute='_compute_dashboard_metrics')
    arpu_actual = fields.Float(string='ARPU Actual', compute='_compute_dashboard_metrics')
    tcd_actual = fields.Float(string='TCD Actual', compute='_compute_dashboard_metrics')
    churn_rate_actual = fields.Float(string='Churn Rate (%)', compute='_compute_dashboard_metrics')
    total_garments = fields.Integer(string='Total Prendas', compute='_compute_dashboard_metrics')
    dashboard_html = fields.Html(string='Tablero Ejecutivo', compute='_compute_dashboard_metrics', sanitize=False)

    def action_refresh_dashboard(self):
        self._compute_dashboard_metrics()
        return True

    def _get_pl_from_accounts(self, accounts, month_start, next_month, year_start, ref_date, fallback_month, fallback_year):
        """
        Retorna (valor_mes, valor_anio_est) desde account.move.line (parent_state='posted').
        Usa -balance (credit - debit) para que ingresos sean positivos y costos/gastos negativos.
        """
        self.ensure_one()
        if not self.use_accounting_pl or not accounts:
            return fallback_month, fallback_year

        MoveLine = self.env['account.move.line']
        base_dom = [
            ('company_id', '=', self.company_id.id),
            ('parent_state', '=', 'posted'),
            ('account_id', 'in', accounts.ids),
        ]
        month_lines = MoveLine.search(base_dom + [
            ('date', '>=', month_start),
            ('date', '<', next_month),
        ])
        ytd_lines = MoveLine.search(base_dom + [
            ('date', '>=', year_start),
            ('date', '<=', ref_date),
        ])
        val_month = -sum(month_lines.mapped('balance'))
        val_ytd = -sum(ytd_lines.mapped('balance'))
        months_elapsed = max(1, ref_date.month)
        val_year_est = (val_ytd / float(months_elapsed)) * 12.0
        return val_month, val_year_est

    @api.depends(
        'report_date', 'company_id', 'target_active_subs', 'target_arpu', 'target_tcd',
        'target_churn_rate', 'target_revenue_churn', 'target_ltv_cac',
        'projection_months', 'cac_manual', 'cli_per_garment',
        'use_accounting_pl',
        'pl_sub_revenue_account_ids', 'pl_inventory_cost_account_ids',
        'pl_garment_sales_account_ids', 'pl_software_dev_account_ids',
        'pl_logistics_ops_account_ids', 'pl_opex_account_ids',
        'pl_inventory_cost_month', 'pl_inventory_cost_year',
        'pl_garment_sales_month', 'pl_garment_sales_year',
        'pl_software_dev_month', 'pl_software_dev_year',
        'pl_logistics_ops_month', 'pl_logistics_ops_year',
        'pl_opex_month', 'pl_opex_year',
    )
    def _compute_dashboard_metrics(self):
        SaleOrder = self.env['sale.order']
        CrmLead = self.env['crm.lead']
        ProductTmpl = self.env['product.template']

        for rec in self:
            ref_date = rec.report_date or date.today()
            month_start = ref_date.replace(day=1)
            next_month = month_start + relativedelta(months=1)
            year_start = ref_date.replace(month=1, day=1)
            days_elapsed = max(1, (ref_date - month_start).days + 1)

            # 1. Suscripciones activas
            active_subs = SaleOrder.search([
                ('is_subscription', '=', True),
                ('subscription_state', '=', '3_progress'),
                ('state', '=', 'sale'),
            ])
            activas = len(active_subs)
            mrr_total = sum(active_subs.mapped('recurring_monthly')) or sum(active_subs.mapped('amount_untaxed'))

            new_subs_month = SaleOrder.search_count([
                ('is_subscription', '=', True),
                ('state', '=', 'sale'),
                ('start_date', '>=', month_start),
                ('start_date', '<', next_month),
            ])
            tcd = new_subs_month / float(days_elapsed)

            churned_subs = SaleOrder.search([
                ('is_subscription', '=', True),
                ('subscription_state', '=', '6_churn'),
                ('write_date', '>=', fields.Datetime.to_datetime(month_start)),
                ('write_date', '<', fields.Datetime.to_datetime(next_month)),
            ])
            churn_count = len(churned_subs)
            churn_base = activas + churn_count
            churn_rate = (churn_count / float(churn_base)) if churn_base else 0.0
            rev_churn_clp = sum(churned_subs.mapped('recurring_monthly')) or sum(churned_subs.mapped('amount_untaxed'))

            open_leads = CrmLead.search([
                ('active', '=', True),
                ('type', 'in', ('lead', 'opportunity')),
                ('probability', '<', 100),
            ])
            leads_count = len(open_leads)
            dcc = (leads_count / tcd) if tcd > 0 else 0.0

            arpu = (mrr_total / float(activas)) if activas else 0.0
            cac = rec.cac_manual or 0.0
            ltv = (arpu / churn_rate) if churn_rate > 0 else (arpu * 12.0)
            ltv_cac = (ltv / cac) if cac > 0 else 0.0

            # 2. Revenue por Plan
            prem_subs = active_subs.filtered(lambda s: 'luxury' not in ' '.join(s.order_line.mapped('name')).lower())
            lux_subs = active_subs - prem_subs

            prem_mrr = sum(prem_subs.mapped('recurring_monthly')) or sum(prem_subs.mapped('amount_untaxed'))
            lux_mrr = sum(lux_subs.mapped('recurring_monthly')) or sum(lux_subs.mapped('amount_untaxed'))
            prem_peso = (len(prem_subs) / float(activas)) if activas else 0.0
            lux_peso = (len(lux_subs) / float(activas)) if activas else 0.0
            prem_net = (prem_mrr / float(len(prem_subs))) if prem_subs else 0.0
            lux_net = (lux_mrr / float(len(lux_subs))) if lux_subs else 0.0
            proj_mult = max(1, rec.projection_months or 6)

            # 3. Inventario
            garments = ProductTmpl.search([('active', '=', True), ('rent_ok', '=', True), ('type', '=', 'consu')])
            total_prendas = len(garments)
            costs = [
                (g.x_studio_valor_de_compra if 'x_studio_valor_de_compra' in g._fields and g.x_studio_valor_de_compra else g.standard_price)
                for g in garments
            ]
            valid_costs = [c for c in costs if c and c > 0]
            cpp = (sum(valid_costs) / len(valid_costs)) if valid_costs else 0.0
            pps = (total_prendas / float(activas)) if activas else 0.0

            # 4. P&L (Contabilidad en vivo o respaldo manual)
            ing_sub_mes, ing_sub_anio = rec._get_pl_from_accounts(
                rec.pl_sub_revenue_account_ids, month_start, next_month, year_start, ref_date,
                mrr_total, mrr_total * proj_mult,
            )
            inv_cost_mes, inv_cost_anio = rec._get_pl_from_accounts(
                rec.pl_inventory_cost_account_ids, month_start, next_month, year_start, ref_date,
                rec.pl_inventory_cost_month, rec.pl_inventory_cost_year,
            )
            garm_sale_mes, garm_sale_anio = rec._get_pl_from_accounts(
                rec.pl_garment_sales_account_ids, month_start, next_month, year_start, ref_date,
                rec.pl_garment_sales_month, rec.pl_garment_sales_year,
            )
            soft_dev_mes, soft_dev_anio = rec._get_pl_from_accounts(
                rec.pl_software_dev_account_ids, month_start, next_month, year_start, ref_date,
                rec.pl_software_dev_month, rec.pl_software_dev_year,
            )
            log_ops_mes, log_ops_anio = rec._get_pl_from_accounts(
                rec.pl_logistics_ops_account_ids, month_start, next_month, year_start, ref_date,
                rec.pl_logistics_ops_month, rec.pl_logistics_ops_year,
            )
            opex_mes, opex_anio = rec._get_pl_from_accounts(
                rec.pl_opex_account_ids, month_start, next_month, year_start, ref_date,
                rec.pl_opex_month, rec.pl_opex_year,
            )

            mb_mes = ing_sub_mes + inv_cost_mes + garm_sale_mes
            mb_anio = ing_sub_anio + inv_cost_anio + garm_sale_anio
            ebitda_mes = mb_mes + soft_dev_mes + log_ops_mes + opex_mes
            ebitda_anio = mb_anio + soft_dev_anio + log_ops_anio + opex_anio

            rec.active_subs_count = activas
            rec.leads_in_progress = leads_count
            rec.arpu_actual = arpu
            rec.tcd_actual = tcd
            rec.churn_rate_actual = churn_rate * 100.0
            rec.total_garments = total_prendas

            def _clp(v):
                return f"${v:,.0f}".replace(',', '.')

            def _pct(v):
                return f"{v * 100:.1f}%"

            def _desv_badge(actual, target, lower_is_better=False):
                if not target:
                    return '<span class="text-muted">—</span>'
                diff = (actual - target) / abs(target)
                good = (diff <= 0) if lower_is_better else (diff >= 0)
                cls = 'text-success fw-bold' if good else 'text-danger fw-bold'
                sign = '+' if diff > 0 else ''
                return f'<span class="{cls}">{sign}{diff * 100:.1f}%</span>'

            diff_subs = activas - rec.target_active_subs
            diff_subs_pct = (diff_subs / float(rec.target_active_subs)) if rec.target_active_subs else 0.0
            target_churn_dec = (rec.target_churn_rate or 0.0) / 100.0
            pl_source_tag = 'Contabilidad (Asientos Publicados)' if rec.use_accounting_pl else 'Valores Manuales'

            html = f"""
            <div style="font-family: Inter, -apple-system, sans-serif; color: #212529;">
                <div class="d-flex justify-content-between align-items-center mb-3 pb-2 border-bottom">
                    <div>
                        <h2 class="mb-0" style="color:#714B67;font-weight:700;">Oulalab — Investor Dashboard</h2>
                        <small class="text-muted">Corte al {ref_date.strftime('%d/%m/%Y')} · Fuente P&amp;L: {pl_source_tag}</small>
                    </div>
                </div>

                <!-- BLOQUE 1: SUSCRIPCIONES & CAPTACIÓN -->
                <div class="card mb-3 shadow-sm">
                    <div class="card-header fw-bold" style="background:#f8f9fa;">1. Suscripciones &amp; Captación</div>
                    <div class="card-body p-0">
                        <table class="table table-sm table-bordered mb-0 text-center align-middle">
                            <thead class="table-light">
                                <tr>
                                    <th rowspan="2" class="text-start">Indicador</th>
                                    <th rowspan="2">Activas</th>
                                    <th rowspan="2">Target E1</th>
                                    <th colspan="2">Activas vs Target</th>
                                    <th colspan="2">TCD (Tasa Conv. Diaria)</th>
                                    <th colspan="2">En Seguimiento</th>
                                </tr>
                                <tr>
                                    <th>N°</th><th>%</th>
                                    <th>Actual</th><th>Target</th>
                                    <th>Total</th><th>DCC*</th>
                                </tr>
                            </thead>
                            <tbody>
                                <tr>
                                    <td class="text-start fw-bold">Suscripciones</td>
                                    <td class="fs-5 fw-bold" style="color:#714B67;">{activas}</td>
                                    <td>{rec.target_active_subs}</td>
                                    <td class="{'text-success fw-bold' if diff_subs >= 0 else 'text-danger fw-bold'}">{diff_subs:+d}</td>
                                    <td class="{'text-success fw-bold' if diff_subs >= 0 else 'text-danger fw-bold'}">{_pct(diff_subs_pct)}</td>
                                    <td class="fw-bold">{tcd:.2f}</td>
                                    <td>{rec.target_tcd:.2f}</td>
                                    <td class="fw-bold">{leads_count}</td>
                                    <td>{dcc:,.1f}</td>
                                </tr>
                            </tbody>
                        </table>
                        <div class="px-3 py-1 text-end text-muted" style="font-size:11px;">* DCC: Días Calle Captación (Leads en seguimiento / TCD)</div>
                    </div>
                </div>

                <div class="row">
                    <!-- BLOQUE 2: MÉTRICAS SUSCRIPCIÓN -->
                    <div class="col-lg-6 mb-3">
                        <div class="card h-100 shadow-sm">
                            <div class="card-header fw-bold" style="background:#f8f9fa;">2. Métricas Suscripción</div>
                            <div class="card-body p-0">
                                <table class="table table-sm table-striped mb-0">
                                    <thead class="table-light">
                                        <tr><th>Métrica</th><th class="text-end">Actual</th><th class="text-end">Target</th><th class="text-end">Desv.</th></tr>
                                    </thead>
                                    <tbody>
                                        <tr><td>Ingreso promedio x suscriptora (ARPU)</td><td class="text-end fw-bold">{_clp(arpu)}</td><td class="text-end">{_clp(rec.target_arpu)}</td><td class="text-end">{_desv_badge(arpu, rec.target_arpu)}</td></tr>
                                        <tr><td>Tasa de conversión diaria (TCD)</td><td class="text-end fw-bold">{tcd:.2f}</td><td class="text-end">{rec.target_tcd:.2f}</td><td class="text-end">{_desv_badge(tcd, rec.target_tcd)}</td></tr>
                                        <tr><td>Churn rate</td><td class="text-end fw-bold">{_pct(churn_rate)}</td><td class="text-end">{_pct(target_churn_dec)}</td><td class="text-end">{_desv_badge(churn_rate, target_churn_dec, lower_is_better=True)}</td></tr>
                                        <tr><td>Revenue churn - $$</td><td class="text-end fw-bold">{_clp(rev_churn_clp)}</td><td class="text-end">{_clp(rec.target_revenue_churn)}</td><td class="text-end">{_desv_badge(rev_churn_clp, rec.target_revenue_churn, lower_is_better=True)}</td></tr>
                                        <tr><td>CAC</td><td class="text-end fw-bold">{_clp(cac)}</td><td class="text-end text-muted">—</td><td class="text-end text-muted">—</td></tr>
                                        <tr><td>LTV</td><td class="text-end fw-bold">{_clp(ltv)}</td><td class="text-end text-muted">—</td><td class="text-end text-muted">—</td></tr>
                                        <tr><td>LTV / CAC</td><td class="text-end fw-bold">{ltv_cac:.2f}x</td><td class="text-end">{rec.target_ltv_cac:.1f}x</td><td class="text-end">{_desv_badge(ltv_cac, rec.target_ltv_cac)}</td></tr>
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    </div>

                    <!-- BLOQUE 3 & 4: REVENUE POR PLAN + INVENTARIO -->
                    <div class="col-lg-6 mb-3">
                        <div class="card mb-3 shadow-sm">
                            <div class="card-header fw-bold" style="background:#f8f9fa;">3. Revenue por Plan</div>
                            <div class="card-body p-0">
                                <table class="table table-sm table-striped mb-0">
                                    <thead class="table-light">
                                        <tr><th>Plan</th><th class="text-end">Peso</th><th class="text-end">Ingreso Neto</th><th class="text-end">Proy. Mes</th><th class="text-end">Proy. Dic ({proj_mult}m)</th></tr>
                                    </thead>
                                    <tbody>
                                        <tr><td class="fw-bold">Premium</td><td class="text-end">{_pct(prem_peso)}</td><td class="text-end">{_clp(prem_net)}</td><td class="text-end fw-bold">{_clp(prem_mrr)}</td><td class="text-end">{_clp(prem_mrr * proj_mult)}</td></tr>
                                        <tr><td class="fw-bold">Luxury</td><td class="text-end">{_pct(lux_peso)}</td><td class="text-end">{_clp(lux_net)}</td><td class="text-end fw-bold">{_clp(lux_mrr)}</td><td class="text-end">{_clp(lux_mrr * proj_mult)}</td></tr>
                                    </tbody>
                                </table>
                            </div>
                        </div>

                        <div class="card shadow-sm">
                            <div class="card-header fw-bold" style="background:#f8f9fa;">4. Inventario</div>
                            <div class="card-body p-0">
                                <table class="table table-sm table-striped mb-0">
                                    <tbody>
                                        <tr><td>Total prendas activas (Alquiler)</td><td class="text-end fw-bold">{total_prendas:,}</td></tr>
                                        <tr><td>Costo Logístico Inventario (CLI) p/ prenda</td><td class="text-end fw-bold">{_clp(rec.cli_per_garment)}</td></tr>
                                        <tr><td>Costo Promedio por prenda (CPP)</td><td class="text-end fw-bold">{_clp(cpp)}</td></tr>
                                        <tr><td>Promedio prendas x suscriptora (PPS)</td><td class="text-end fw-bold">{pps:.2f}</td></tr>
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- BLOQUE 5: P&L -->
                <div class="card shadow-sm">
                    <div class="card-header fw-bold" style="background:#f8f9fa;">5. P&amp;L (Estado de Resultados)</div>
                    <div class="card-body p-0">
                        <table class="table table-sm table-bordered mb-0">
                            <thead class="table-light">
                                <tr><th>Concepto</th><th class="text-end">Mes en reporte</th><th class="text-end">Año (Est.)</th></tr>
                            </thead>
                            <tbody>
                                <tr><td>Ingresos suscripciones</td><td class="text-end">{_clp(ing_sub_mes)}</td><td class="text-end">{_clp(ing_sub_anio)}</td></tr>
                                <tr><td>Costo Inventario</td><td class="text-end text-danger">{_clp(inv_cost_mes)}</td><td class="text-end text-danger">{_clp(inv_cost_anio)}</td></tr>
                                <tr><td>Ingreso venta prendas</td><td class="text-end">{_clp(garm_sale_mes)}</td><td class="text-end">{_clp(garm_sale_anio)}</td></tr>
                                <tr class="table-secondary fw-bold"><td>Margen Bruto</td><td class="text-end">{_clp(mb_mes)}</td><td class="text-end">{_clp(mb_anio)}</td></tr>
                                <tr><td>Desarrollo Software</td><td class="text-end text-danger">{_clp(soft_dev_mes)}</td><td class="text-end text-danger">{_clp(soft_dev_anio)}</td></tr>
                                <tr><td>Gasto logístico y operaciones</td><td class="text-end text-danger">{_clp(log_ops_mes)}</td><td class="text-end text-danger">{_clp(log_ops_anio)}</td></tr>
                                <tr><td>Gasto operacional</td><td class="text-end text-danger">{_clp(opex_mes)}</td><td class="text-end text-danger">{_clp(opex_anio)}</td></tr>
                                <tr class="table-dark fw-bold"><td>Última línea</td><td class="text-end">{_clp(ebitda_mes)}</td><td class="text-end">{_clp(ebitda_anio)}</td></tr>
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
            """
            rec.dashboard_html = Markup(html)
