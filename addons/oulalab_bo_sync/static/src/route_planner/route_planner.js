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

        // 1. Oficina Central / Bodega (SIEMPRE visible)
        const hub = this.state.hub;
        if (hub && hub.has_coords) {
            const hubIcon = L.divIcon({
                className: "oulalab-hub-marker",
                html: `<div style="background:#714B67;color:#fff;width:34px;height:34px;border-radius:50%;display:flex;align-items:center;justify-content:center;border:3px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.4);font-size:15px;"><i class="fa fa-home"></i></div>`,
                iconSize: [34, 34],
                iconAnchor: [17, 17],
            });
            L.marker([hub.lat, hub.lng], { icon: hubIcon, zIndexOffset: 1000 })
                .bindPopup(`<b>${hub.name}</b><br/>${hub.address}<br/><small>Origen y Regreso Fijo</small>`)
                .addTo(this.markersLayer);
            bounds.push([hub.lat, hub.lng]);
        }

        // 2. Solo las paradas con checkbox activado aparecen en el mapa
        const activeStops = this.getActiveStops();
        const seenCoords = {};
        for (const stop of activeStops) {
            const seqIdx = this.state.routeOrder.indexOf(stop.stop_key);
            const label = seqIdx >= 0 ? String(seqIdx + 1) : "•";
            const bgColor =
                stop.action_type === "both" ? "#8e44ad"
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
            const delHtml = stop.action_type !== "pickup"
                ? c.deliveries.map((o) => `<div>🚚 <b>Entrega:</b> ${o.name} (${o.status_label})</div>`).join("")
                : "";
            const pickHtml = stop.action_type !== "delivery"
                ? c.pickups.map((o) => `<div>📦 <b>Retiro:</b> ${o.name} (${o.task || o.status_label})</div>`).join("")
                : "";
            const badgeSwap = stop.action_type === "both"
                ? `<div class="badge text-bg-dark mb-1">Mismo viaje: Retiro + Entrega</div>`
                : "";

            L.marker([lat, lng], { icon })
                .bindPopup(`<b>${stop.name}</b><br/><small>${stop.address}</small><hr class="my-1"/>${badgeSwap}${pickHtml}${delHtml}`)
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
        if (!sel.selected && this.selectedStopsCount >= 23) {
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

    async onOptimizeRoute() {
        const activeStops = this.getActiveStops();
        if (!activeStops.length) {
            this.notification.add("Marca al menos una clienta para trazar la ruta.", { type: "warning" });
            return;
        }
        this.state.routing = true;
        try {
            const payload = activeStops.map((s) => ({
                stop_key: s.stop_key,
                partner_id: s.partner_id,
                name: s.name,
                lat: s.lat,
                lng: s.lng,
                action_type: s.action_type,
                must_precede_key: s.must_precede_key || null,
            }));
            const res = await this.orm.call("sale.order", "compute_optimal_rental_route", [
                this.state.hub,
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
