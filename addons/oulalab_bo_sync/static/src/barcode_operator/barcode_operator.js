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
            screen: "home",
            loading: false,
            counts: { picking: 0, delivery: 0, returns: 0, in_5asec: 0, in_repair: 0 },
            racks: [],
            loc5asecName: "",
            locRepairName: "",

            // Ubicaciones (Origen opcional en Transferencia Interna + Destino)
            sourceLocationId: "",
            selectedLocationId: "",
            fiveAsecMode: "to_5asec",
            repairNote: "",
            scanValue: "",
            recentScans: [],

            // Sesión de Inventario (para confirmar al final)
            inventoryQueue: [],

            // Previsualización visual antes de confirmar movimiento (Rack/5asec/Reparación)
            pendingMove: null,

            // Picking / Entregas / Devoluciones
            pickingFilter: "all",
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
        this.state.pendingMove = null;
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

    async onScanLocationCamera(targetField) {
        if (!this.hasCamera) {
            this.notification.add("Cámara no disponible en este navegador.", { type: "warning" });
            return;
        }
        try {
            const barcode = await scanBarcode(this.env);
            if (!barcode) return;
            const res = await this.orm.call("oulalab.barcode.operator", "operator_lookup_location", [barcode]);
            if (res.ok) {
                this.state[targetField] = String(res.location_id);
                this.state.pendingMove = null;
                this.notification.add(res.message, { type: "success" });
            } else {
                this.notification.add(res.message, { type: "danger" });
            }
        } catch {
            // Usuario cerró el escáner
        }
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
        if (this.isOrderScreen && this.state.activePickingId) {
            const res = await this.orm.call("oulalab.barcode.operator", "operator_picking_scan", [
                this.state.activePickingId,
                code,
            ]);
            if (res.ok) {
                await this.loadPickings();
            }
            this.pushLog(res.ok, res.message);
            this.focusScanInput();
            return;
        }

        // Flujos con previsualización visual de Ubicación Actual y validaciones
        let flowType = this.state.screen;
        if (flowType === "5asec") {
            flowType = this.state.fiveAsecMode;
        } else if (flowType === "repair") {
            flowType = "to_repair";
        }

        const srcId = flowType === "internal_rack" && this.state.sourceLocationId
            ? Number(this.state.sourceLocationId)
            : false;
        const dstId = ["inventory", "internal_rack", "from_5asec"].includes(flowType) && this.state.selectedLocationId
            ? Number(this.state.selectedLocationId)
            : false;

        const res = await this.orm.call("oulalab.barcode.operator", "operator_preview_garment", [
            code,
            flowType,
            srcId,
            dstId,
        ]);

        if (!res.ok) {
            this.pushLog(false, res.message);
            this.focusScanInput();
            return;
        }

        if (res.type === "location") {
            this.state.selectedLocationId = String(res.location_id);
            this.state.pendingMove = null;
            this.pushLog(true, res.message);
            this.focusScanInput();
            return;
        }

        if (flowType === "inventory") {
            const already = this.state.inventoryQueue.some((i) => i.product_id === res.product_id);
            if (already) {
                this.notification.add(`${res.sku || res.name} ya está en la lista de inventario.`, { type: "warning" });
            } else {
                this.state.inventoryQueue.unshift(res);
                this.notification.add(`Agregada al conteo: ${res.sku || res.name}`, { type: "info" });
            }
        } else {
            this.state.pendingMove = { ...res, flowType };
        }
        this.focusScanInput();
    }

    removeInventoryItem(productId) {
        this.state.inventoryQueue = this.state.inventoryQueue.filter((i) => i.product_id !== productId);
    }

    async onConfirmInventory() {
        if (!this.state.inventoryQueue.length) return;
        this.state.loading = true;
        try {
            const productIds = this.state.inventoryQueue.map((i) => i.product_id);
            const res = await this.orm.call("oulalab.barcode.operator", "operator_inventory_confirm", [
                Number(this.state.selectedLocationId),
                productIds,
            ]);
            this.pushLog(res.ok, res.message);
            if (res.ok) {
                this.state.inventoryQueue = [];
            }
        } finally {
            this.state.loading = false;
            this.focusScanInput();
        }
    }

    async onConfirmPendingMove() {
        const pm = this.state.pendingMove;
        if (!pm) return;
        this.state.loading = true;
        try {
            const srcId = pm.flowType === "internal_rack" && this.state.sourceLocationId
                ? Number(this.state.sourceLocationId)
                : false;
            const res = await this.orm.call("oulalab.barcode.operator", "operator_move_garment_confirmed", [
                pm.product_id,
                pm.flowType,
                srcId,
                pm.target_location_id || false,
                pm.flowType === "to_repair" ? (this.state.repairNote || "") : "",
            ]);
            this.pushLog(res.ok, res.message);
            if (res.ok) {
                this.state.pendingMove = null;
                if (pm.flowType === "to_repair") {
                    this.state.repairNote = "";
                }
            }
        } finally {
            this.state.loading = false;
            this.focusScanInput();
        }
    }

    cancelPendingMove() {
        this.state.pendingMove = null;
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
