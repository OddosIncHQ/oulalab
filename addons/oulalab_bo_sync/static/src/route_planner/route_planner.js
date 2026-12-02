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
            selectedIds: new Set(),
            routeOrder: [], // [partner_id, ...]
            routeSummary: null, // { distance_km, duration_min, google_maps_url, engine }
        });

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

            // Mantener solo selecciones vigentes en el listado actual
            const validIds = new Set(this.state.clients.map((c) => c.partner_id));
            const nextSel = new Set();
            for (const pid of this.state.selectedIds) {
                if (validIds.has(pid)) {
                    nextSel.add(pid);
                }
            }
            this.state.selectedIds = nextSel;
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
                {
                    maxZoom: 19,
                    attribution: "© Mapbox © OpenStreetMap",
                }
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

        // 1. Oficina Central / Bodega de Despacho (SIEMPRE visible)
        const hub = this.state.hub;
        if (hub && hub.has_coords) {
            const hubIcon = L.divIcon({
                className: "oulalab-hub-marker",
                html: `<div style="background:#714B67;color:#fff;width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.4);font-size:15px;"><i class="fa fa-home"></i></div>`,
                iconSize: [34, 34],
                iconAnchor: [17, 17],
            });
            L.marker([hub.lat, hub.lng], { icon: hubIcon, zIndexOffset: 1000 })
                .bindPopup(`<b>${hub.name}</b><br/>${hub.address}<br/><small>Origen y Regreso de Ruta</small>`)
                .addTo(this.markersLayer);
            bounds.push([hub.lat, hub.lng]);
        }

        // 2. Solo las clientas con checkbox ACTIVADO aparecen en el mapa
        const selectedClients = this.state.clients.filter(
            (c) => this.state.selectedIds.has(c.partner_id) && c.has_coords
        );

        for (const client of selectedClients) {
            const seqIdx = this.state.routeOrder.indexOf(client.partner_id);
            const label = seqIdx >= 0 ? String(seqIdx + 1) : "•";
            const hasDel = client.deliveries.length > 0;
            const hasPick = client.pickups.length > 0;
            const bgColor = hasDel && hasPick ? "#8e44ad" : hasDel ? "#0d6efd" : "#d9534f";

            const icon = L.divIcon({
                className: "oulalab-client-marker",
                html: `<div style="background:${bgColor};color:#fff;min-width:28px;height:28px;padding:0 6px;border-radius:14px;display:flex;align-items:center;justify-content:center;border:2px solid #fff;box-shadow:0 2px 5px rgba(0,0,0,0.35);font-weight:700;font-size:12px;">${label}</div>`,
                iconSize: [28, 28],
                iconAnchor: [14, 14],
            });

            const delHtml = client.deliveries.map((o) => `<div>🚚 <b>Entrega:</b> ${o.name} (${o.status_label})</div>`).join("");
            const pickHtml = client.pickups.map((o) => `<div>📦 <b>Retiro:</b> ${o.name} (${o.task || o.status_label})</div>`).join("");

            L.marker([client.lat, client.lng], { icon })
                .bindPopup(`<b>${client.name}</b><br/><small>${client.address}</small><hr class="my-1"/>${delHtml}${pickHtml}`)
                .addTo(this.markersLayer);
            bounds.push([client.lat, client.lng]);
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
                `${client.name} no tiene coordenadas geolocalizadas. Usa el botón de geolocalizar primero.`,
                { type: "warning" }
            );
            return;
        }
        const next = new Set(this.state.selectedIds);
        if (next.has(client.partner_id)) {
            next.delete(client.partner_id);
        } else {
            if (next.size >= 23) {
                this.notification.add("Máximo 23 paradas por ruta para enrutamiento Mapbox.", { type: "warning" });
                return;
            }
            next.add(client.partner_id);
        }
        this.state.selectedIds = next;
        this.clearRouteOverlay();
        this.renderMarkers();
    }

    clearSelection() {
        this.state.selectedIds = new Set();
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

    async onOptimizeRoute() {
        const selected = this.state.clients.filter(
            (c) => this.state.selectedIds.has(c.partner_id) && c.has_coords
        );
        if (!selected.length) {
            this.notification.add("Marca al menos una clienta en el listado para trazar la ruta.", { type: "warning" });
            return;
        }

        this.state.routing = true;
        try {
            const res = await this.orm.call("sale.order", "compute_optimal_rental_route", [
                this.state.hub,
                selected.map((c) => ({ partner_id: c.partner_id, name: c.name, lat: c.lat, lng: c.lng })),
            ]);
            if (res.error) {
                this.notification.add(res.error, { type: "danger" });
                return;
            }
            this.state.routeOrder = res.ordered_partner_ids || [];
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

    get stopSequenceMap() {
        const m = {};
        this.state.routeOrder.forEach((pid, idx) => {
            m[pid] = idx + 1;
        });
        return m;
    }
}

registry.category("actions").add("oulalab_rental_route_planner", OulalabRentalRoutePlanner);
