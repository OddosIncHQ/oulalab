import json
import math
import urllib.parse
import urllib.request
from datetime import timedelta
from odoo import api, fields, models


def _haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def _satisfies_precedence(seq):
    pos = {s['stop_key']: idx for idx, s in enumerate(seq)}
    for s in seq:
        after_key = s.get('must_precede_key')
        if after_key and after_key in pos and pos[s['stop_key']] > pos[after_key]:
            return False
    return True


def _solve_tsp_roundtrip(hub, stops):
    """Ordena paradas (ida y vuelta al Hub) con Vecino Más Cercano + 2-opt respetando precedencias."""
    if len(stops) <= 1:
        return stops

    blocked_by = {}
    for s in stops:
        if s.get('must_precede_key'):
            blocked_by.setdefault(s['must_precede_key'], set()).add(s['stop_key'])

    unvisited = list(stops)
    visited_keys = set()
    route = []
    curr_lat, curr_lng = hub['lat'], hub['lng']

    while unvisited:
        eligible = [
            i for i, s in enumerate(unvisited)
            if blocked_by.get(s['stop_key'], set()).issubset(visited_keys)
        ]
        if not eligible:
            eligible = list(range(len(unvisited)))
        best_i = min(
            eligible,
            key=lambda i: _haversine_km(curr_lat, curr_lng, unvisited[i]['lat'], unvisited[i]['lng']),
        )
        nxt = unvisited.pop(best_i)
        route.append(nxt)
        visited_keys.add(nxt['stop_key'])
        curr_lat, curr_lng = nxt['lat'], nxt['lng']

    def _total_dist(seq):
        pts = [hub] + seq + [hub]
        return sum(
            _haversine_km(pts[i]['lat'], pts[i]['lng'], pts[i + 1]['lat'], pts[i + 1]['lng'])
            for i in range(len(pts) - 1)
        )

    improved = True
    while improved:
        improved = False
        best_d = _total_dist(route)
        for i in range(len(route) - 1):
            for j in range(i + 1, len(route)):
                cand = route[:i] + route[i:j + 1][::-1] + route[j + 1:]
                if not _satisfies_precedence(cand):
                    continue
                d = _total_dist(cand)
                if d + 1e-6 < best_d:
                    route = cand
                    best_d = d
                    improved = True
    return route


class SaleOrderRoutePlanner(models.Model):
    _inherit = 'sale.order'

    @api.model
    def _get_dispatch_hub_partner(self):
        """
        Retorna el contacto de la Oficina Central / Bodega de Despacho.
        Se puede personalizar creando el parámetro de sistema 'oulalab_bo_sync.hub_partner_id';
        por defecto usa el contacto de la compañía (Oulalab Chile Spa).
        """
        icp = self.env['ir.config_parameter'].sudo()
        hub_pid = icp.get_param('oulalab_bo_sync.hub_partner_id')
        if hub_pid and str(hub_pid).isdigit():
            partner = self.env['res.partner'].browse(int(hub_pid)).exists()
            if partner:
                return partner
        return self.env.company.partner_id

    @api.model
    def get_rental_route_planner_data(self, filter_mode='pending', search_term=''):
        """
        Retorna:
          - mapbox_token: token configurado en Odoo Enterprise (web_map.token_map_box)
          - hub: datos y coordenadas de Oficina Central / Bodega de Despacho
          - clients: listado agrupado por clienta con sus órdenes activas de entrega y retiro
        filter_mode:
          - 'pending' (default): próximas a entregar + pendientes de devolución
          - 'deliveries': solo próximas a entregar
          - 'pickups': solo pendientes de devolución
          - 'all_active': todos los arriendos activos
        """
        today = fields.Date.context_today(self)
        upcoming_limit = today + timedelta(days=3)
        icp = self.env['ir.config_parameter'].sudo()
        mapbox_token = icp.get_param('web_map.token_map_box') or ''

        hub_partner = self._get_dispatch_hub_partner()
        hub_addr = ', '.join(filter(None, [hub_partner.street, hub_partner.street2, hub_partner.city]))
        hub = {
            'partner_id': hub_partner.id,
            'name': f"Oficina Central / Bodega ({hub_partner.name})",
            'address': hub_addr or 'Sin dirección configurada en Compañía',
            'lat': hub_partner.partner_latitude or 0.0,
            'lng': hub_partner.partner_longitude or 0.0,
            'has_coords': bool(hub_partner.partner_latitude and hub_partner.partner_longitude),
        }

        delivery_statuses = ('picking', 'packing', 'ready_dispatch')
        active_statuses = ('picking', 'packing', 'ready_dispatch', 'active_rent', 'pickup_process')

        orders = self.search([
            ('is_rental_order', '=', True),
            ('state', '=', 'sale'),
            ('x_rental_op_status', 'in', active_statuses),
        ], order='rental_start_date asc, id desc')

        status_labels = dict(self._fields['x_rental_op_status'].selection)
        clients_map = {}

        for order in orders:
            # Usar dirección de despacho si existe, sino la del cliente
            partner = order.partner_shipping_id or order.partner_id
            if not partner:
                continue

            op_status = order.x_rental_op_status
            ret_date = order.rental_return_date.date() if order.rental_return_date else False
            is_delivery = op_status in delivery_statuses
            is_pending_pickup = (
                op_status == 'pickup_process'
                or bool(order.x_bo_return_order_id)
                or (op_status == 'active_rent' and ret_date and ret_date <= upcoming_limit)
            )

            if filter_mode == 'deliveries' and not is_delivery:
                continue
            elif filter_mode == 'pickups' and not is_pending_pickup:
                continue
            elif filter_mode == 'pending' and not (is_delivery or is_pending_pickup):
                continue

            p_key = partner.id
            if p_key not in clients_map:
                addr = ', '.join(filter(None, [partner.street, partner.street2, partner.city]))
                clients_map[p_key] = {
                    'partner_id': partner.id,
                    # Una dirección de despacho suele no tener nombre propio: va el de la clienta.
                    'name': partner.name or order.partner_id.name or partner.display_name or '',
                    'address': addr or 'Sin dirección registrada',
                    'city': partner.city or '',
                    'phone': partner.phone or '',
                    'lat': partner.partner_latitude or 0.0,
                    'lng': partner.partner_longitude or 0.0,
                    'has_coords': bool(partner.partner_latitude and partner.partner_longitude),
                    'deliveries': [],
                    'pickups': [],
                    'other_active': [],
                }

            order_info = {
                'id': order.id,
                'name': order.name,
                'status': op_status,
                'status_label': status_labels.get(op_status, op_status),
                'task': order.x_rental_today_task or '',
                'line': (order.x_rental_business_line or 'tcn').upper(),
                'start_date': order.rental_start_date.strftime('%d/%m') if order.rental_start_date else '',
                'return_date': order.rental_return_date.strftime('%d/%m') if order.rental_return_date else '',
            }

            if is_delivery:
                clients_map[p_key]['deliveries'].append(order_info)
            elif is_pending_pickup:
                clients_map[p_key]['pickups'].append(order_info)
            else:
                clients_map[p_key]['other_active'].append(order_info)

        clients = list(clients_map.values())
        if search_term:
            q = search_term.strip().lower()
            clients = [
                c for c in clients
                if q in c['name'].lower()
                or q in c['address'].lower()
                or any(q in o['name'].lower() for o in (c['deliveries'] + c['pickups'] + c['other_active']))
            ]

        clients.sort(key=lambda c: (c['name'] or '').lower())
        return {
            'mapbox_token': mapbox_token,
            'hub': hub,
            'clients': clients,
        }

    @api.model
    def geolocalize_route_partners(self, partner_ids):
        """Ejecuta geo_localize() de Odoo sobre los contactos sin coordenadas."""
        partners = self.env['res.partner'].browse(partner_ids).exists()
        if partners and hasattr(partners, 'geo_localize'):
            partners.geo_localize()
        return True

    @api.model
    def compute_optimal_rental_route(self, hub, stops):
        """
        Calcula la ruta óptima (ida y vuelta al Hub) considerando tráfico en vivo (mapbox/driving-traffic).
        Soporta paradas combinadas ('both') o separadas ('pickup' / 'delivery') con restricción de precedencia.
        """
        if not hub or not hub.get('lat') or not hub.get('lng'):
            return {'error': 'La Oficina Central / Bodega no tiene coordenadas geolocalizadas.'}
        if not stops:
            return {'error': 'Selecciona al menos una parada con coordenadas válidas.'}

        icp = self.env['ir.config_parameter'].sudo()
        token = icp.get_param('web_map.token_map_box') or ''

        has_precedence = any(s.get('must_precede_key') for s in stops)
        ordered_stops = _solve_tsp_roundtrip(hub, stops)
        geometry = None
        distance_km = 0.0
        duration_min = 0.0
        engine = 'local'

        # 1. Mapbox Optimization API con tráfico (solo si <= 11 paradas y sin restricciones de precedencia)
        if token and len(stops) <= 11 and not has_precedence:
            all_pts = [hub] + stops
            coord_str = ';'.join(f"{p['lng']},{p['lat']}" for p in all_pts)
            for profile in ('driving-traffic', 'driving'):
                url = (
                    f"https://api.mapbox.com/optimized-trips/v1/mapbox/{profile}/{coord_str}"
                    f"?source=first&roundtrip=true&geometries=geojson&overview=full&access_token={token}"
                )
                try:
                    with urllib.request.urlopen(url, timeout=15) as resp:
                        data = json.loads(resp.read().decode('utf-8'))
                    if data.get('code') == 'Ok' and data.get('trips'):
                        trip = data['trips'][0]
                        geometry = trip.get('geometry')
                        distance_km = round((trip.get('distance') or 0.0) / 1000.0, 1)
                        duration_min = round((trip.get('duration') or 0.0) / 60.0)
                        waypoints = data.get('waypoints', [])
                        indexed = [
                            (wp.get('waypoint_index', orig_idx), stops[orig_idx - 1])
                            for orig_idx, wp in enumerate(waypoints) if orig_idx > 0
                        ]
                        indexed.sort(key=lambda x: x[0])
                        ordered_stops = [item[1] for item in indexed]
                        engine = f'mapbox_optimization_{profile}'
                        break
                except Exception:
                    continue

        # 2. Mapbox Directions API con tráfico (para 12-23 paradas o cuando hay precedencia Retiro/Entrega)
        if not geometry and token and len(ordered_stops) <= 23:
            all_pts = [hub] + ordered_stops + [hub]
            coord_str = ';'.join(f"{p['lng']},{p['lat']}" for p in all_pts)
            for profile in ('driving-traffic', 'driving'):
                url = (
                    f"https://api.mapbox.com/directions/v5/mapbox/{profile}/{coord_str}"
                    f"?geometries=geojson&overview=full&access_token={token}"
                )
                try:
                    with urllib.request.urlopen(url, timeout=15) as resp:
                        data = json.loads(resp.read().decode('utf-8'))
                    if data.get('code') == 'Ok' and data.get('routes'):
                        route = data['routes'][0]
                        geometry = route.get('geometry')
                        distance_km = round((route.get('distance') or 0.0) / 1000.0, 1)
                        duration_min = round((route.get('duration') or 0.0) / 60.0)
                        engine = f'mapbox_directions_{profile}'
                        break
                except Exception:
                    continue

        if not geometry:
            pts = [hub] + ordered_stops + [hub]
            geometry = {
                'type': 'LineString',
                'coordinates': [[p['lng'], p['lat']] for p in pts],
            }
            distance_km = round(
                sum(
                    _haversine_km(pts[i]['lat'], pts[i]['lng'], pts[i + 1]['lat'], pts[i + 1]['lng'])
                    for i in range(len(pts) - 1)
                ),
                1,
            )
            duration_min = round(distance_km * 2.5)

        origin_str = f"{hub['lat']},{hub['lng']}"
        waypoints_str = '|'.join(f"{s['lat']},{s['lng']}" for s in ordered_stops)
        gmaps_url = (
            "https://www.google.com/maps/dir/?api=1"
            f"&origin={urllib.parse.quote(origin_str)}"
            f"&destination={urllib.parse.quote(origin_str)}"
            f"&waypoints={urllib.parse.quote(waypoints_str)}"
            "&travelmode=driving"
        )

        return {
            'ordered_stop_keys': [s['stop_key'] for s in ordered_stops],
            'geometry': geometry,
            'distance_km': distance_km,
            'duration_min': duration_min,
            'engine': engine,
            'google_maps_url': gmaps_url,
        }
