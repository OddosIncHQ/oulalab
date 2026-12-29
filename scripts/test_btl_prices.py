"""Pruebas de bo_btl_prices.py y sync_btl_prices_odoo.py con datos ficticios (sin BO, Odoo ni red).

    python scripts/test_btl_prices.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bo_btl_prices as P  # noqa: E402
import sync_btl_prices_odoo as S  # noqa: E402

IDS = {'tax_sale': 9, 'tax_purchase': 8, 'recurrence': 14, 'sub_pricelist': 179, 'base_unit': 2}


def tmpl(id_, sku, garment='', price=0, taxes=(3, 9), sup=(5, 8), base=False):
    return {'id': id_, 'default_code': f'{sku}-0000{id_ % 10}', 'x_bo_sku': sku,
            'bo_garment_id': garment, 'list_price': price, 'taxes_id': list(taxes),
            'supplier_taxes_id': list(sup), 'base_unit_id': base, 'base_unit_count': 1}


class ParseAmount(unittest.TestCase):
    def test_formats(self):
        for raw in (115000, '115000', '$115.000', '115.000,00', '$ 115,000', {'amountClp': 115000}):
            self.assertEqual(P.parse_amount(raw), 115000, raw)
        for raw in ('', None, 0, '-', True, 'abc'):
            self.assertIsNone(P.parse_amount(raw), raw)


class BuildRows(unittest.TestCase):
    def test_flat_fields(self):
        rows = P.build_rows([{'sku': 'A-M', 'garmentId': 'g1', 'subscriberPriceClp': 92000,
                              'publicPriceClp': 115000}])
        self.assertEqual((rows[0]['Suscriptora'], rows[0]['Público general'], rows[0]['Diferencia']),
                         (92000, 115000, 23000))
        self.assertEqual(rows[0]['ID prenda BO'], 'g1')

    def test_nested_objects(self):
        rows = P.build_rows([{'variantId': 'v1', 'prices': {'subscriber': {'amountClp': 72000},
                                                           'public': {'amountClp': 90000}}}],
                            {'v1': {'sku': 'B-S', 'name': 'Vestido', 'garmentId': 'g2'}})
        r = rows[0]
        self.assertEqual((r['SKU'], r['ID prenda BO'], r['Suscriptora'], r['Público general']),
                         ('B-S', 'g2', 72000, 90000))

    def test_tier_list(self):
        rows = P.build_rows([{'sku': 'C-L', 'tiers': [{'tier': 'SUBSCRIBER', 'amountClp': 80000},
                                                      {'tier': 'PUBLIC', 'amountClp': 100000}]}])
        self.assertEqual((rows[0]['Suscriptora'], rows[0]['Público general']), (80000, 100000))

    def test_unknown_shape_gives_no_prices(self):
        rows = P.build_rows([{'sku': 'D-M', 'foo': 1, 'bar': 'x'}])
        self.assertEqual(P.priced(rows), [])

    def test_table(self):
        rows = P.rows_from_table(['SKU', 'Suscriptora', 'Público general', 'Diferencia'],
                                 [['E-M', '$92.000', '$115.000', '$23.000'], ['', '', '', '']])
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['Suscriptora'], rows[0]['Público general']), (92000, 115000))

    def test_shape_has_no_values(self):
        shape = P.describe_shape({'items': [{'sku': 'SECRET', 'price': 115000}]})
        self.assertNotIn('SECRET', shape)
        self.assertNotIn('115000', shape)


class PriceLists(unittest.TestCase):
    LISTS = [({'id': 'a', 'name': 'btl_subscriber', 'status': 'active'},
              [{'variantId': 'v1', 'priceClp': 92000}, {'variantId': 'v2', 'amount': '$72.000'}]),
             ({'id': 'b', 'name': 'btl_public', 'status': 'active'},
              [{'variantId': 'v1', 'priceClp': 115000, 'compareAtPrice': 200000}]),
             ({'id': 'c', 'name': 'btl_public2', 'status': 'draft'},
              [{'variantId': 'v2', 'priceClp': 1}])]

    def test_roles(self):
        roles = [P.price_list_role(pl) for pl, _ in self.LISTS]
        self.assertEqual(roles, ['Suscriptora', 'Público general', None])

    def test_rows(self):
        rows = {r['ID de variante']: r for r in P.rows_from_price_lists(
            self.LISTS, {'v1': {'sku': 'A-M', 'garmentId': 'g1'}, 'v2': {'sku': 'B-S'}})}
        self.assertEqual((rows['v1']['SKU'], rows['v1']['Suscriptora'], rows['v1']['Público general'],
                          rows['v1']['Diferencia'], rows['v1']['ID prenda BO']), ('A-M', 92000, 115000, 23000, 'g1'))
        self.assertEqual((rows['v2']['Suscriptora'], rows['v2']['Público general']), (72000, ''))


class Plan(unittest.TestCase):
    def test_prices_taxes_and_pricings(self):
        templates = [tmpl(1, 'A-M', 'g1'), tmpl(2, 'A-M', 'g1'), tmpl(3, 'B-S'),
                     tmpl(4, 'Z-XS', price=10, taxes=(9,), sup=(8,), base=[2, 'x'])]
        pricings = [{'id': 50, 'product_template_id': [1, ''], 'recurrence_id': [14, 'BTL'],
                     'pricelist_id': False, 'price': 1}]
        rows = [{'SKU': 'A-M', 'ID prenda BO': 'g1', 'Suscriptora': '92000', 'Público general': '115000'},
                {'SKU': 'B-S', 'Suscriptora': '', 'Público general': '90000'},
                {'SKU': 'NOPE', 'Suscriptora': '1', 'Público general': ''},
                {'SKU': 'Q', 'Suscriptora': '200000', 'Público general': '100000'},
                {'SKU': 'X-X', 'Suscriptora': '50000', 'Público general': '60000'}]
        out = S.plan(rows, templates, pricings, IDS)
        self.assertAlmostEqual(out['template_writes'][1]['list_price'], 96638.655462)
        self.assertEqual(out['template_writes'][1]['taxes_id'], [(6, 0, [9])])
        self.assertEqual(out['template_writes'][1]['base_unit_id'], 2)
        self.assertIn(2, out['template_writes'])            # las dos unidades del mismo SKU
        self.assertAlmostEqual(out['pricing_writes'][50], 96638.655462)
        creates = {(c['product_template_id'], c.get('pricelist_id', False)) for c in out['pricing_creates']}
        self.assertEqual(creates, {(1, 179), (2, False), (2, 179), (3, False)})
        self.assertNotIn(4, out['template_writes'])          # sin precio y sin config_all
        self.assertEqual(out['not_found'], ['X-X'])
        self.assertEqual(dict(out['skipped']), {'NOPE': 'monto fuera de rango (1)',
                                                'Q': 'suscriptora mayor que público'})

    def test_idempotent_and_config_all(self):
        templates = [tmpl(1, 'A-M', price=S.net(115000), taxes=(9,), sup=(8,), base=[2, 'x']),
                     tmpl(5, 'OTHER')]
        pricings = [{'id': 50, 'product_template_id': [1, ''], 'recurrence_id': [14, 'BTL'],
                     'pricelist_id': False, 'price': S.net(115000)}]
        rows = [{'SKU': 'A-M', 'Suscriptora': '', 'Público general': '115000'}]
        out = S.plan(rows, templates, pricings, IDS, config_all=True)
        self.assertNotIn(1, out['template_writes'])
        self.assertEqual(out['pricing_writes'], {})
        self.assertEqual(out['template_writes'][5], {'taxes_id': [(6, 0, [9])],
                                                     'supplier_taxes_id': [(6, 0, [8])]})


class VariantMatch(unittest.TestCase):
    def test_same_template_matched_twice_is_not_duplicated(self):
        # Una misma plantilla cruzada por prenda BO (fila 1) y por SKU (fila 2) antes encolaba el
        # precio de alquiler dos veces para la misma (plantilla, recurrencia, lista); Odoo rechaza
        # ese duplicado y abortaba el lote entero. Ahora debe quedar un solo create por combinación.
        rows = [{'SKU': 'A-M', 'ID prenda BO': 'g1', 'Público general': '119000', 'Suscriptora': '95000'},
                {'SKU': 'A-M', 'Público general': '119000', 'Suscriptora': '95000'}]
        out = S.plan(rows, [tmpl(1, 'A-M', 'g1')], [], IDS)
        keys = [(c['product_template_id'], c['recurrence_id'], c.get('pricelist_id', False))
                for c in out['pricing_creates']]
        self.assertEqual(len(keys), len(set(keys)), f'creates duplicados: {keys}')
        self.assertEqual(sorted(keys), [(1, 14, False), (1, 14, 179)])

    def test_variant_wins(self):
        a, b = tmpl(1, 'A-M', 'g1'), tmpl(2, 'A-M', 'g1')
        b['x_studio_id_bo_variante'] = 'v9'
        out = S.plan([{'SKU': 'A-M', 'ID de variante': 'v9', 'ID prenda BO': 'g1',
                       'Suscriptora': '', 'Público general': '90000'}], [a, b], [], IDS)
        self.assertEqual(set(out['template_writes']), {2})


class SizesNotInOdoo(unittest.TestCase):
    def test_other_size_of_same_garment_is_not_touched(self):
        only_s = tmpl(1, 'A-S', 'g1')
        rows = [{'SKU': 'A-M', 'ID prenda BO': 'g1', 'Suscriptora': '92000', 'Público general': '115000'},
                {'SKU': 'A-L', 'ID prenda BO': 'g1', 'Suscriptora': '92000', 'Público general': '115000'}]
        out = S.plan(rows, [only_s], [], IDS)
        self.assertEqual(out['template_writes'], {})
        self.assertEqual(out['pricing_creates'], [])
        self.assertEqual(sorted(out['not_found']), ['A-L', 'A-M'])


class SetPriceSplit(unittest.TestCase):
    def test_set_price_is_split_between_pieces(self):
        top, skirt = tmpl(1, 'X-CJT-AKA-L', 'g1'), tmpl(2, 'X-CJT-AKA-L', 'g1')
        rows = [{'SKU': 'X-CJT-AKA-L', 'ID prenda BO': 'g1', 'Suscriptora': '92000', 'Público general': '115000'}]
        out = S.plan(rows, [top, skirt], [], IDS)
        self.assertAlmostEqual(out['template_writes'][1]['list_price'], S.net(57500))
        self.assertAlmostEqual(out['template_writes'][2]['list_price'], S.net(57500))
        subs = [c['price'] for c in out['pricing_creates'] if c.get('pricelist_id') == 179]
        self.assertEqual([round(x, 2) for x in subs], [round(S.net(46000), 2)] * 2)

    def test_single_piece_set_keeps_full_price(self):
        out = S.plan([{'SKU': 'X-CJT-LUNGA-S', 'Suscriptora': '', 'Público general': '115000'}],
                     [tmpl(1, 'X-CJT-LUNGA-S')], [], IDS)
        self.assertAlmostEqual(out['template_writes'][1]['list_price'], S.net(115000))

    def test_complete_sets_are_not_split(self):
        rows = [{'SKU': 'PV26SHN-IQC-CJT-TAVIRA-L', 'Suscriptora': '', 'Público general': '115000'}]
        out = S.plan(rows, [tmpl(1, 'PV26SHN-IQC-CJT-TAVIRA-L'), tmpl(2, 'PV26SHN-IQC-CJT-TAVIRA-L')], [], IDS)
        self.assertAlmostEqual(out['template_writes'][1]['list_price'], S.net(115000))

    def test_bo_stock_two_sets_of_two_pieces(self):
        rows = [{'SKU': 'X-CJT-AKA-L', 'Stock BO': '2', 'Suscriptora': '', 'Público general': '100000'}]
        units = [tmpl(i, 'X-CJT-AKA-L') for i in (1, 2, 3, 4)]
        out = S.plan(rows, units, [], IDS)
        self.assertAlmostEqual(out['template_writes'][3]['list_price'], S.net(50000))

    def test_two_units_of_normal_garment_are_not_split(self):
        out = S.plan([{'SKU': 'A-M', 'Suscriptora': '', 'Público general': '90000'}],
                     [tmpl(1, 'A-M'), tmpl(2, 'A-M')], [], IDS)
        self.assertAlmostEqual(out['template_writes'][2]['list_price'], S.net(90000))


class PublicPricelist(unittest.TestCase):
    def test_archived_base_pricelist_follows_public(self):
        ids = dict(IDS, public_pricelists=[172])
        pricings = [{'id': 60, 'product_template_id': [1, ''], 'recurrence_id': [14, 'BTL'],
                     'pricelist_id': [172, 'Precio de Arriendo Base'], 'price': 75630.25}]
        rows = [{'SKU': 'A-M', 'Suscriptora': '', 'Público general': '115000'}]
        out = S.plan(rows, [tmpl(1, 'A-M')], pricings, ids)
        self.assertAlmostEqual(out['pricing_writes'][60], 96638.655462)
        self.assertEqual([c.get('pricelist_id', False) for c in out['pricing_creates']], [False])

    def test_subscriber_price_never_overwritten_by_public(self):
        ids = dict(IDS, public_pricelists=[172])
        pricings = [{'id': 61, 'product_template_id': [1, ''], 'recurrence_id': [14, 'BTL'],
                     'pricelist_id': [179, 'Suscriber'], 'price': 50000.0}]
        rows = [{'SKU': 'A-M', 'Suscriptora': '92000', 'Público general': '115000'}]
        out = S.plan(rows, [tmpl(1, 'A-M')], pricings, ids)
        self.assertAlmostEqual(out['pricing_writes'][61], S.net(92000))


if __name__ == '__main__':
    unittest.main()
