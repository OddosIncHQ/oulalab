{
    'name': 'Oulalab - Importador Banco de Chile',
    'version': '1.0.0',
    'category': 'Accounting/Localizations',
    'summary': 'Ingesta de movimientos de Banco de Chile (panel navegador) '
               'a líneas de extracto bancario, con deduplicación por (fecha, monto).',
    'description': '''
        Recibe los movimientos que el panel del navegador lee del portal de
        Banco de Chile (Banconexión 2.0) y los crea como account.bank.statement.line
        en el diario bancario (por defecto, código BCH), sin descargar ningún
        archivo y sin duplicar movimientos ya cargados.

        Expone:
          - Método ORM account.bank.statement.line.import_bch_movements(movements)
          - Endpoint JSON POST /oulalab/bch/import (auth=user) para el panel.

        Deduplicación por (fecha, monto) para ser robusto a reetiquetados de glosa
        en Odoo; opcionalmente exacta por external_id (Nº de documento). La
        categorización (contrapartida / partner) la siguen resolviendo los modelos
        de conciliación de Odoo, igual que las líneas actuales del diario BCH.
    ''',
    'author': 'Oulalab Chile SpA',
    'website': 'https://oulalab.com',
    'license': 'LGPL-3',
    'depends': ['account'],
    'data': [],
    'installable': True,
    'application': False,
}
