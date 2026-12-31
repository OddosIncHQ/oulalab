/** @odoo-module **/

import { Component, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { loadCSS, loadJS } from "@web/core/assets";

export class OulalabRentalRoutePlanner extends Component {
    static template = "oulalab_bo_sync.RentalRoutePlanner";

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.mapContainerRef = useRef("mapContainer");

        this.map = null;
        this.markersLayer = null;
        this.routeLayer = null;

        this.state = useState({
            loading: true,
            routing: false,
            filterMode: "pending",
            searchTerm: "",
            mapboxToken: "",
            hub: null,
            clients: [],
            // { [partner_id]: { selected: bool, sameTrip: bool, pickup: bool, delivery: bool, orderPolicy: 'pickup_first'|'delivery_first' } }
            selection: {},
            routeOrder: [], // [stop_key, ...]
            routeSummary: null,
            // Configuración de inicio / final independientes de la ruta.
            routeConfig: {
                startMode: "hub",      // 'hub' | 'address' | 'contact'
                startQuery: "",        // texto de dirección libre
                startPoint: null,      // {lat, lng, name} resuelto (address/contact)
                endMode: "hub",        // 'hub' | 'same' | 'open' | 'address' | 'contact'
                endQuery: "",
                endPoint: null,
                resolving: false,
            },
            // Puntos obligatorios de tránsito que la ruta debe incluir sí o sí.
            mandatory: [],             // [{ key, mode, query, name, lat, lng, has_coords }]
            // Buscador de contactos compartido (inicio / final / punto obligatorio).
            picker: { field: null, term: "", results: [], loading: false },
        });
        this._mandatorySeq = 0;

        onMounted(async () => {
            await this.ensureLeaflet();
            await this.loadData();
            this.initMap();
            this.renderMarkers();
        });

        onWillUnmount(() => {
            if (this.map) {
                this.map.remove();
                this.map = null;
            }
        });
    }

    async ensureLeaflet() {
        if (!window.L) {
            await Promise.all([
                loadCSS("/web_map/static/lib/leaflet/leaflet.css"),
                loadJS("/web_map/static/lib/leaflet/leaflet.js"),
            ]);
        }
    }

    getClientSel(client) {
        if (!this.state.selection[client.partner_id]) {
            this.state.selection[client.partner_id] = {
                selected: false,
                sameTrip: true,
                pickup: client.pickups.length > 0,
                delivery: client.deliveries.length > 0,
                orderPolicy: "pickup_first", // Política estándar: Retiro antes que Entrega
            };
        }
        return this.state.selection[client.partner_id];
    }

    hasBothOps(client) {
        return client.deliveries.length > 0 && client.pickups.length > 0;
    }

    /** Construye la lista de paradas activas según checkboxes y regla "Mismo viaje". */
    getActiveStops() {
        const stops = [];
        for (const client of this.state.clients) {
            const sel = this.state.selection[client.partner_id];
            if (!sel || !sel.selected || !client.has_coords) continue;

            const hasBoth = this.hasBothOps(client);
            if (hasBoth && sel.sameTrip) {
                stops.push({
                    stop_key: `${client.partner_id}_both`,
                    partner_id: client.partner_id,
                    name: client.name,
                    address: client.address,
                    lat: client.lat,
                    lng: client.lng,
                    action_type: "both",
                    client,
                });
            } else if (hasBoth && !sel.sameTrip) {
                const pKey = `${client.partner_id}_pickup`;
                const dKey = `${client.partner_id}_delivery`;
                if (sel.pickup) {
                    stops.push({
                        stop_key: pKey,
                        partner_id: client.partner_id,
                        name: `${client.name} (Retiro)`,
                        address: client.address,
                        lat: client.lat,
                        lng: client.lng,
                        action_type: "pickup",
                        must_precede_key: sel.delivery && sel.orderPolicy === "pickup_first" ? dKey : null,
                        client,
                    });
                }
                if (sel.delivery) {
                    stops.push({
                        stop_key: dKey,
                        partner_id: client.partner_id,
                        name: `${client.name} (Entrega)`,
                        address: client.address,
                        lat: client.lat,
                        lng: client.lng,
                        action_type: "delivery",
                        must_precede_key: sel.pickup && sel.orderPolicy === "delivery_first" ? pKey : null,
                        client,
                    });
                }
            } else {
                const type = client.deliveries.length > 0 ? "delivery" : "pickup";
                stops.push({
                    stop_key: `${client.partner_id}_${type}`,
                    partner_id: client.partner_id,
                    name: client.name,
                    address: client.address,
                    lat: client.lat,
                    lng: client.lng,
                    action_type: type,
                    client,
                });
            }
        }
        return stops;
    }

    get selectedStopsCount() {
        return this.getActiveStops().length;
    }

    async loadData() {
        this.state.loading = true;
        try {
            const res = await this.orm.call(
                "sale.order",
                "get_rental_route_planner_data",
                [],
                {
                    filter_mode: this.state.filterMode,
                    search_term: this.state.searchTerm,
                }
            );
            this.state.mapboxToken = res.mapbox_token || "";
            this.state.hub = res.hub;
            this.state.clients = res.clients || [];

            for (const c of this.state.clients) {
                this.getClientSel(c);
            }
            this.clearRouteOverlay();
        } finally {
            this.state.loading = false;
            if (this.map) {
                this.renderMarkers();
            }
        }
    }

    initMap() {
        const L = window.L;
        if (!L || !this.mapContainerRef.el) return;

        const hub = this.state.hub;
        const center = hub && hub.has_coords ? [hub.lat, hub.lng] : [-33.39, -70.54];
        this.map = L.map(this.mapContainerRef.el, { zoomControl: true }).setView(center, 12);

        if (this.state.mapboxToken) {
            L.tileLayer(
                `https://api.mapbox.com/styles/v1/mapbox/streets-v12/tiles/256/{z}/{x}/{y}@2x?access_token=${this.state.mapboxToken}`,
                { maxZoom: 19, attribution: "© Mapbox © OpenStreetMap" }
            ).addTo(this.map);
        } else {
            L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
                maxZoom: 19,
                attribution: "© OpenStreetMap",
            }).addTo(this.map);
        }

        this.markersLayer = L.layerGroup().addTo(this.map);
        this.routeLayer = L.layerGroup().addTo(this.map);
    }

    clearRouteOverlay() {
        this.state.routeOrder = [];
        this.state.routeSummary = null;
        if (this.routeLayer) {
            this.routeLayer.clearLayers();
        }
    }

    renderMarkers() {
        const L = window.L;
        if (!L || !this.map || !this.markersLayer) return;

        this.markersLayer.clearLayers();
        const bounds = [];

        // 1. Anclas de Inicio y Final (según la configuración elegida).
        const cfg = this.state.routeConfig;
        const startPreview = cfg.startMode === "hub" ? this.hubPoint() : cfg.startPoint;
        let endPreview = null;
        if (cfg.endMode === "hub") endPreview = this.hubPoint();
        else if (cfg.endMode === "same") endPreview = startPreview;
        else if (cfg.endMode === "open") endPreview = null;
        else endPreview = cfg.endPoint;

        const samePt = (a, b) => a && b && Math.abs(a.lat - b.lat) < 1e-7 && Math.abs(a.lng - b.lng) < 1e-7;

        if (startPreview) {
            const startIcon = L.divIcon({
                className: "oulalab-start-marker",
                html: `<div style="background:#198754;color:#fff;width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.4);font-size:15px;"><i class="fa fa-flag"></i></div>`,
                iconSize: [34, 34],
                iconAnchor: [17, 17],
            });
            L.marker([startPreview.lat, startPreview.lng], { icon: startIcon, zIndexOffset: 1100 })
                .bindPopup(`<b>Inicio</b><br/>${startPreview.name || ""}`)
                .addTo(this.markersLayer);
            bounds.push([startPreview.lat, startPreview.lng]);
        }
        // El final solo se dibuja aparte si es un punto fijo distinto del inicio.
        if (endPreview && !samePt(endPreview, startPreview)) {
            const endIcon = L.divIcon({
                className: "oulalab-end-marker",
                html: `<div style="background:#212529;color:#fff;width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.4);font-size:15px;"><i class="fa fa-flag-checkered"></i></div>`,
                iconSize: [34, 34],
                iconAnchor: [17, 17],
            });
            L.marker([endPreview.lat, endPreview.lng], { icon: endIcon, zIndexOffset: 1100 })
                .bindPopup(`<b>Final</b><br/>${endPreview.name || ""}`)
                .addTo(this.markersLayer);
            bounds.push([endPreview.lat, endPreview.lng]);
        }

        // 2. Paradas activas (clientas) + puntos obligatorios de tránsito.
        const activeStops = [...this.getActiveStops(), ...this.getMandatoryStops()];
        const seenCoords = {};
        for (const stop of activeStops) {
            const seqIdx = this.state.routeOrder.indexOf(stop.stop_key);
            const label = seqIdx >= 0 ? String(seqIdx + 1) : "•";
            const bgColor =
                stop.action_type === "transit" ? "#fd7e14"
                : stop.action_type === "both" ? "#8e44ad"
                : stop.action_type === "delivery" ? "#0d6efd"
                : "#d9534f";

            // Pequeño desplazamiento visual si hay 2 paradas separadas en el mismo domicilio
            const coordKey = `${stop.lat.toFixed(5)},${stop.lng.toFixed(5)}`;
            const offsetCount = seenCoords[coordKey] || 0;
            seenCoords[coordKey] = offsetCount + 1;
            const lat = stop.lat + offsetCount * 0.00018;
            const lng = stop.lng + offsetCount * 0.00018;

            const icon = L.divIcon({
                className: "oulalab-client-marker",
                html: `<div style="background:${bgColor};color:#fff;min-width:28px;height:28px;padding:0 6px;border-radius:14px;display:flex;align-items:center;justify-content:center;border:2px solid #fff;box-shadow:0 2px 5px rgba(0,0,0,0.35);font-weight:700;font-size:12px;">${label}</div>`,
                iconSize: [28, 28],
                iconAnchor: [14, 14],
            });

            const c = stop.client;
            let popupExtra = "";
            if (stop.action_type === "transit") {
                popupExtra = `<div class="badge text-bg-warning">Punto obligatorio de tránsito</div>`;
            } else if (c) {
                const delHtml = stop.action_type !== "pickup"
                    ? c.deliveries.map((o) => `<div>🚚 <b>Entrega:</b> ${o.name} (${o.status_label})</div>`).join("")
                    : "";
                const pickHtml = stop.action_type !== "delivery"
                    ? c.pickups.map((o) => `<div>📦 <b>Retiro:</b> ${o.name} (${o.task || o.status_label})</div>`).join("")
                    : "";
                const badgeSwap = stop.action_type === "both"
                    ? `<div class="badge text-bg-dark mb-1">Mismo viaje: Retiro + Entrega</div>`
                    : "";
                popupExtra = `${badgeSwap}${pickHtml}${delHtml}`;
            }

            L.marker([lat, lng], { icon })
                .bindPopup(`<b>${stop.name}</b><br/><small>${stop.address}</small><hr class="my-1"/>${popupExtra}`)
                .addTo(this.markersLayer);
            bounds.push([lat, lng]);
        }

        if (bounds.length === 1) {
            this.map.setView(bounds[0], 13);
        } else if (bounds.length > 1) {
            this.map.fitBounds(bounds, { padding: [40, 40], maxZoom: 15 });
        }
    }

    toggleClient(client) {
        if (!client.has_coords) {
            this.notification.add(
                `${client.name} no tiene coordenadas geolocalizadas. Usa "Geolocalizar" primero.`,
                { type: "warning" }
            );
            return;
        }
        const sel = this.getClientSel(client);
        if (!sel.selected && this.totalStopsCount >= 23) {
            this.notification.add("Máximo 23 paradas por ruta para enrutamiento Mapbox.", { type: "warning" });
            return;
        }
        sel.selected = !sel.selected;
        if (sel.selected && !sel.pickup && !sel.delivery) {
            sel.pickup = client.pickups.length > 0;
            sel.delivery = client.deliveries.length > 0;
        }
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    toggleSameTrip(client) {
        const sel = this.getClientSel(client);
        sel.sameTrip = !sel.sameTrip;
        if (!sel.sameTrip && !sel.pickup && !sel.delivery) {
            sel.pickup = true;
            sel.delivery = true;
        }
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    toggleSubOp(client, field) {
        const sel = this.getClientSel(client);
        sel[field] = !sel[field];
        if (!sel.pickup && !sel.delivery) {
            sel.selected = false;
        }
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    onOrderPolicyChange(client, ev) {
        const sel = this.getClientSel(client);
        sel.orderPolicy = ev.target.value;
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    clearSelection() {
        for (const pid of Object.keys(this.state.selection)) {
            this.state.selection[pid].selected = false;
        }
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    async onFilterChange(mode) {
        this.state.filterMode = mode;
        await this.loadData();
    }

    async onSearchInput(ev) {
        this.state.searchTerm = ev.target.value;
        await this.loadData();
    }

    async onGeolocalizePartner(partnerId) {
        await this.orm.call("sale.order", "geolocalize_route_partners", [[partnerId]]);
        this.notification.add("Geolocalización ejecutada. Recargando mapa...", { type: "info" });
        await this.loadData();
    }

    // ----- Inicio / Final / Puntos obligatorios -------------------------------

    hubPoint() {
        const hub = this.state.hub;
        if (hub && hub.has_coords) {
            return { lat: hub.lat, lng: hub.lng, name: hub.name };
        }
        return null;
    }

    /** Geocodifica una dirección libre vía backend (Mapbox). Retorna {lat,lng,name} o null. */
    async geocodeQuery(query) {
        const q = (query || "").trim();
        if (!q) {
            this.notification.add("Escribe una dirección para buscar.", { type: "warning" });
            return null;
        }
        const res = await this.orm.call("sale.order", "geocode_address", [q]);
        if (res.error) {
            this.notification.add(res.error, { type: "danger" });
            return null;
        }
        return { lat: res.lat, lng: res.lng, name: res.label };
    }

    async onGeocodeStart() {
        const cfg = this.state.routeConfig;
        const pt = await this.geocodeQuery(cfg.startQuery);
        if (pt) {
            cfg.startPoint = pt;
            this.clearRouteOverlay();
            this.renderMarkers();
        }
    }

    async onGeocodeEnd() {
        const cfg = this.state.routeConfig;
        const pt = await this.geocodeQuery(cfg.endQuery);
        if (pt) {
            cfg.endPoint = pt;
            this.clearRouteOverlay();
            this.renderMarkers();
        }
    }

    // OWL no admite sentencias `if` en handlers inline del template, por eso el
    // Enter se maneja en estos métodos en vez de dentro de la expresión t-on-keydown.
    onStartKeydown(ev) {
        if (ev.key === "Enter") {
            this.onGeocodeStart();
        }
    }

    onEndKeydown(ev) {
        if (ev.key === "Enter") {
            this.onGeocodeEnd();
        }
    }

    onMandatoryKeydown(wp, ev) {
        if (ev.key === "Enter") {
            this.onGeocodeMandatory(wp);
        }
    }

    onStartModeChange(ev) {
        this.state.routeConfig.startMode = ev.target.value;
        this.state.routeConfig.startPoint = null;
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    onEndModeChange(ev) {
        this.state.routeConfig.endMode = ev.target.value;
        this.state.routeConfig.endPoint = null;
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    /** Punto de inicio resuelto (o null + aviso). */
    async resolveStart() {
        const cfg = this.state.routeConfig;
        if (cfg.startMode === "hub") {
            const pt = this.hubPoint();
            if (!pt) {
                this.notification.add("La Oficina Central / Bodega no tiene coordenadas. Geolocalízala primero.", { type: "warning" });
            }
            return pt;
        }
        if (cfg.startMode === "contact") {
            if (!cfg.startPoint) {
                this.notification.add("Elige un contacto para el inicio de la ruta.", { type: "warning" });
            }
            return cfg.startPoint;
        }
        // address
        if (!cfg.startPoint) {
            cfg.startPoint = await this.geocodeQuery(cfg.startQuery);
        }
        return cfg.startPoint;
    }

    /** Punto final resuelto. Retorna {point, open}: open=true => ruta abierta. */
    async resolveEnd(startPoint) {
        const cfg = this.state.routeConfig;
        if (cfg.endMode === "open") {
            return { point: null, open: true };
        }
        if (cfg.endMode === "same") {
            return { point: startPoint, open: false };
        }
        if (cfg.endMode === "hub") {
            const pt = this.hubPoint();
            if (!pt) {
                this.notification.add("La Oficina Central / Bodega no tiene coordenadas para el regreso.", { type: "warning" });
            }
            return { point: pt, open: false };
        }
        if (cfg.endMode === "contact") {
            if (!cfg.endPoint) {
                this.notification.add("Elige un contacto para el final de la ruta.", { type: "warning" });
            }
            return { point: cfg.endPoint, open: false };
        }
        // address
        if (!cfg.endPoint) {
            cfg.endPoint = await this.geocodeQuery(cfg.endQuery);
        }
        return { point: cfg.endPoint, open: false };
    }

    // ----- Buscador de contactos (inicio / final / obligatorio) ---------------

    openPicker(field) {
        this.state.picker = { field, term: "", results: [], loading: false };
    }

    closePicker() {
        this.state.picker = { field: null, term: "", results: [], loading: false };
    }

    async onPickerSearch(ev) {
        const term = ev.target.value;
        this.state.picker.term = term;
        if (!term || term.trim().length < 2) {
            this.state.picker.results = [];
            return;
        }
        this.state.picker.loading = true;
        try {
            const res = await this.orm.call("sale.order", "search_route_contacts", [term]);
            this.state.picker.results = res || [];
        } finally {
            this.state.picker.loading = false;
        }
    }

    async pickContact(contact) {
        const field = this.state.picker.field;
        let point = { lat: contact.lat, lng: contact.lng, name: contact.name };
        if (!contact.has_coords) {
            const res = await this.orm.call("sale.order", "get_partner_point", [contact.partner_id]);
            if (res.error) {
                this.notification.add(res.error, { type: "danger" });
                return;
            }
            point = { lat: res.lat, lng: res.lng, name: res.name };
        }
        if (field === "start") {
            this.state.routeConfig.startPoint = point;
        } else if (field === "end") {
            this.state.routeConfig.endPoint = point;
        } else if (field && field.startsWith("wp_")) {
            const wp = this.state.mandatory.find((m) => m.key === field);
            if (wp) {
                wp.name = point.name;
                wp.lat = point.lat;
                wp.lng = point.lng;
                wp.has_coords = true;
            }
        }
        this.closePicker();
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    // ----- Puntos obligatorios de tránsito ------------------------------------

    addMandatory() {
        this._mandatorySeq += 1;
        this.state.mandatory.push({
            key: `wp_${this._mandatorySeq}`,
            mode: "address",   // 'address' | 'contact'
            query: "",
            name: "",
            lat: null,
            lng: null,
            has_coords: false,
        });
    }

    removeMandatory(key) {
        const idx = this.state.mandatory.findIndex((m) => m.key === key);
        if (idx >= 0) {
            this.state.mandatory.splice(idx, 1);
            this.clearRouteOverlay();
            this.renderMarkers();
        }
    }

    onMandatoryModeChange(wp, ev) {
        wp.mode = ev.target.value;
        wp.name = "";
        wp.query = "";
        wp.lat = null;
        wp.lng = null;
        wp.has_coords = false;
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    async onGeocodeMandatory(wp) {
        const pt = await this.geocodeQuery(wp.query);
        if (pt) {
            wp.name = pt.name;
            wp.lat = pt.lat;
            wp.lng = pt.lng;
            wp.has_coords = true;
            this.clearRouteOverlay();
            this.renderMarkers();
        }
    }

    /** Paradas obligatorias ya resueltas, en formato de stop. */
    getMandatoryStops() {
        return this.state.mandatory
            .filter((m) => m.has_coords && m.lat != null && m.lng != null)
            .map((m) => ({
                stop_key: m.key,
                partner_id: null,
                name: m.name || "Punto obligatorio",
                address: m.name || "",
                lat: m.lat,
                lng: m.lng,
                action_type: "transit",
                client: null,
            }));
    }

    get totalStopsCount() {
        return this.getActiveStops().length + this.getMandatoryStops().length;
    }

    // --------------------------------------------------------------------------

    async onOptimizeRoute() {
        const activeStops = this.getActiveStops();
        const mandatoryStops = this.getMandatoryStops();
        const allStops = [...activeStops, ...mandatoryStops];
        if (!allStops.length) {
            this.notification.add("Marca al menos una clienta o agrega un punto obligatorio para trazar la ruta.", { type: "warning" });
            return;
        }
        this.state.routing = true;
        try {
            const startPoint = await this.resolveStart();
            if (!startPoint) {
                return;
            }
            const { point: endPoint } = await this.resolveEnd(startPoint);
            // resolveEnd ya avisa si un modo con punto fijo no quedó resuelto.
            const cfg = this.state.routeConfig;
            const endUnresolved =
                (cfg.endMode === "contact" || cfg.endMode === "address" || cfg.endMode === "hub") && !endPoint;
            if (endUnresolved) {
                return;
            }
            const payload = allStops.map((s) => ({
                stop_key: s.stop_key,
                partner_id: s.partner_id,
                name: s.name,
                lat: s.lat,
                lng: s.lng,
                action_type: s.action_type,
                must_precede_key: s.must_precede_key || null,
            }));
            const res = await this.orm.call("sale.order", "compute_optimal_rental_route", [
                startPoint,
                endPoint || false,
                payload,
            ]);
            if (res.error) {
                this.notification.add(res.error, { type: "danger" });
                return;
            }
            this.state.routeOrder = res.ordered_stop_keys || [];
            this.state.routeSummary = res;

            this.routeLayer.clearLayers();
            if (res.geometry && window.L) {
                window.L.geoJSON(res.geometry, {
                    style: { color: "#714B67", weight: 5, opacity: 0.85 },
                }).addTo(this.routeLayer);
            }
            this.renderMarkers();
        } finally {
            this.state.routing = false;
        }
    }

    async onOpenGoogleMaps() {
        if (!this.state.routeSummary) {
            await this.onOptimizeRoute();
        }
        if (this.state.routeSummary && this.state.routeSummary.google_maps_url) {
            window.open(this.state.routeSummary.google_maps_url, "_blank");
        }
    }

    openOrder(orderId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "sale.order",
            res_id: orderId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    getSequenceBadgesForPartner(partnerId) {
        const badges = [];
        this.state.routeOrder.forEach((key, idx) => {
            if (key.startsWith(`${partnerId}_`)) {
                const suffix = key.split("_")[1];
                const tag = suffix === "both" ? "Swap" : suffix === "pickup" ? "Retiro" : "Entrega";
                badges.push({ num: idx + 1, tag });
            }
        });
        return badges;
    }
}

registry.category("actions").add("oulalab_rental_route_planner", OulalabRentalRoutePlanner);
