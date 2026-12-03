/** @odoo-module **/

import { Component, onMounted, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { scanBarcode } from "@web/core/barcode/barcode_dialog";

export class OulalabBarcodeOperator extends Component {
    static template = "oulalab_bo_sync.BarcodeOperator";

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.scanInputRef = useRef("scanInput");
        this.hasCamera = Boolean(
            typeof scanBarcode === "function" &&
            navigator.mediaDevices &&
            navigator.mediaDevices.getUserMedia
        );

        this.state = useState({
            // home | inventory | picking | delivery | return | internal_rack | 5asec | repair
            screen: "home",
            loading: false,
            counts: { picking: 0, delivery: 0, returns: 0, in_5asec: 0, in_repair: 0 },
            racks: [],
            loc5asecName: "",
            locRepairName: "",

            // Inventario, 5asec y Transferencia Interna
            selectedLocationId: "",
            fiveAsecMode: "to_5asec", // to_5asec | from_5asec
            repairNote: "",
            scanValue: "",
            recentScans: [],

            // Picking / Entregas / Devoluciones
            pickingFilter: "all", // all | tcn | btl
            pickings: [],
            activePickingId: null,
        });

        onMounted(async () => {
            await this.loadDashboard();
        });
    }

    get isOrderScreen() {
        return ["picking", "delivery", "return"].includes(this.state.screen);
    }

    async loadDashboard() {
        this.state.loading = true;
        try {
            const data = await this.orm.call("oulalab.barcode.operator", "get_operator_dashboard_data", []);
            this.state.counts = data.counts;
            this.state.racks = data.racks || [];
            this.state.loc5asecName = data.loc_5asec_name;
            this.state.locRepairName = data.loc_repair_name;
            if (!this.state.selectedLocationId && this.state.racks.length) {
                this.state.selectedLocationId = String(this.state.racks[0].id);
            }
        } finally {
            this.state.loading = false;
        }
    }

    focusScanInput() {
        setTimeout(() => {
            if (this.scanInputRef.el) {
                this.scanInputRef.el.focus();
            }
        }, 120);
    }

    async openScreen(screen) {
        this.state.screen = screen;
        this.state.scanValue = "";
        this.state.activePickingId = null;
        this.state.pickingFilter = "all";
        if (["picking", "delivery", "return"].includes(screen)) {
            await this.loadPickings();
        } else if (screen === "home") {
            await this.loadDashboard();
        } else {
            this.focusScanInput();
        }
    }

    async loadPickings() {
        this.state.loading = true;
        try {
            this.state.pickings = await this.orm.call(
                "oulalab.barcode.operator",
                "get_pending_picking_orders",
                [this.state.pickingFilter, this.state.screen]
            );
        } finally {
            this.state.loading = false;
        }
    }

    get activePicking() {
        return this.state.pickings.find((p) => p.id === this.state.activePickingId) || null;
    }

    openPicking(pk) {
        this.state.activePickingId = pk.id;
        this.focusScanInput();
    }

    async onPickingFilter(filter) {
        this.state.pickingFilter = filter;
        this.state.activePickingId = null;
        await this.loadPickings();
    }

    async onScanCamera() {
        if (!this.hasCamera) {
            this.notification.add("Cámara no disponible en este navegador. Usa el campo de escaneo.", { type: "warning" });
            return;
        }
        try {
            const barcode = await scanBarcode(this.env);
            if (barcode) {
                await this.processScannedCode(barcode);
            }
        } catch {
            // Usuario cerró el escáner
        }
    }

    async onScanKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            const val = this.state.scanValue.trim();
            this.state.scanValue = "";
            if (val) {
                await this.processScannedCode(val);
            }
        }
    }

    async onSubmitManualScan() {
        const val = this.state.scanValue.trim();
        this.state.scanValue = "";
        if (val) {
            await this.processScannedCode(val);
        }
    }

    pushLog(ok, message) {
        this.state.recentScans.unshift({
            id: Date.now() + Math.random(),
            ok,
            message,
            time: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
        });
        if (this.state.recentScans.length > 15) {
            this.state.recentScans.pop();
        }
        this.notification.add(message, { type: ok ? "success" : "danger" });
    }

    async processScannedCode(code) {
        if (this.state.screen === "inventory") {
            const res = await this.orm.call("oulalab.barcode.operator", "operator_inventory_scan", [
                code,
                this.state.selectedLocationId ? Number(this.state.selectedLocationId) : false,
            ]);
            if (res.ok && res.type === "location") {
                this.state.selectedLocationId = String(res.location_id);
            }
            this.pushLog(res.ok, res.message);
        } else if (this.isOrderScreen && this.state.activePickingId) {
            const res = await this.orm.call("oulalab.barcode.operator", "operator_picking_scan", [
                this.state.activePickingId,
                code,
            ]);
            if (res.ok) {
                await this.loadPickings();
            }
            this.pushLog(res.ok, res.message);
        } else if (this.state.screen === "internal_rack") {
            const res = await this.orm.call("oulalab.barcode.operator", "operator_move_garment", [
                code,
                "internal_rack",
                this.state.selectedLocationId ? Number(this.state.selectedLocationId) : false,
                "",
            ]);
            if (res.ok && res.type === "location") {
                this.state.selectedLocationId = String(res.location_id);
            }
            this.pushLog(res.ok, res.message);
        } else if (this.state.screen === "5asec") {
            const res = await this.orm.call("oulalab.barcode.operator", "operator_move_garment", [
                code,
                this.state.fiveAsecMode,
                this.state.fiveAsecMode === "from_5asec" && this.state.selectedLocationId
                    ? Number(this.state.selectedLocationId)
                    : false,
                "",
            ]);
            if (res.ok && res.type === "location") {
                this.state.selectedLocationId = String(res.location_id);
            }
            this.pushLog(res.ok, res.message);
        } else if (this.state.screen === "repair") {
            const res = await this.orm.call("oulalab.barcode.operator", "operator_move_garment", [
                code,
                "to_repair",
                false,
                this.state.repairNote || "",
            ]);
            if (res.ok) {
                this.state.repairNote = "";
            }
            this.pushLog(res.ok, res.message);
        }
        this.focusScanInput();
    }

    async onValidatePicking() {
        if (!this.state.activePickingId) return;
        const res = await this.orm.call("oulalab.barcode.operator", "operator_picking_validate", [
            this.state.activePickingId,
        ]);
        this.pushLog(res.ok, res.message);
        if (res.ok) {
            this.state.activePickingId = null;
            await this.loadPickings();
        }
    }

    async onSanitizeAllStock() {
        this.state.loading = true;
        try {
            const res = await this.orm.call("oulalab.barcode.operator", "action_sanitize_all_garments_stock", []);
            this.notification.add(
                `Saneamiento completo: ${res.fixed_products} prendas corregidas (${res.adjusted_serials} series a 0, ${res.adjusted_others} ubicaciones limpiadas).`,
                { type: "success" }
            );
            await this.loadDashboard();
        } finally {
            this.state.loading = false;
        }
    }
}

registry.category("actions").add("oulalab_barcode_operator", OulalabBarcodeOperator);
