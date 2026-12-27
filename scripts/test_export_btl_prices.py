"""Pruebas de cómo export_btl_prices.py abre las pantallas de BO, con una página simulada
(sin BO, navegador ni red).

    python scripts/test_export_btl_prices.py

Necesita el paquete playwright instalado: de él solo se usa la excepción de tiempo agotado.
"""
import io
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

AQUI = os.path.dirname(os.path.abspath(__file__))

try:
    from playwright.sync_api import TimeoutError as PlaywrightTimeout
except ImportError:  # sin playwright el script no se puede importar
    PlaywrightTimeout = None


class PaginaSimulada:
    """Anota lo que el script le pide a la página. Con quieta=False la red nunca queda en
    silencio; con con_tabla=False la tabla no aparece."""

    def __init__(self, quieta=True, con_tabla=True):
        self.quieta, self.con_tabla, self.pedidos = quieta, con_tabla, []

    def goto(self, url, wait_until=None, timeout=None):
        self.pedidos.append(('goto', url, wait_until))

    def locator(self, selector):
        pagina = self

        class Localizador:
            @property
            def first(self):
                return self

            def wait_for(self, state=None, timeout=None):
                pagina.pedidos.append(('tabla', selector))
                if not pagina.con_tabla:
                    raise PlaywrightTimeout('la tabla no apareció')

        return Localizador()

    def wait_for_load_state(self, state, timeout=None):
        self.pedidos.append(('red', state))
        if not self.quieta:
            raise PlaywrightTimeout('la red no queda en silencio')

    def wait_for_timeout(self, ms):
        self.pedidos.append(('pausa', ms))


@unittest.skipIf(PlaywrightTimeout is None, 'playwright no está instalado')
class OpenScreen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # El script crea bo_exports/ y bo_debug/ donde corre y exige las credenciales de BO.
        cls._antes = os.getcwd()
        cls._tmp = tempfile.TemporaryDirectory()
        os.chdir(cls._tmp.name)
        os.environ.setdefault('BO_EMAIL', 'prueba@example.com')
        os.environ.setdefault('BO_PASSWORD', 'clave-de-prueba')
        sys.path.insert(0, AQUI)
        import export_btl_prices
        cls.E = export_btl_prices

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls._antes)
        cls._tmp.cleanup()

    def _open(self, pagina, **kw):
        salida = io.StringIO()
        with redirect_stdout(salida):
            self.E._open_screen(pagina, '/book-the-look/prices', '/book-the-look/prices', **kw)
        return salida.getvalue()

    def test_navigation_does_not_wait_for_network_idle(self):
        pagina = PaginaSimulada()
        self._open(pagina)
        self.assertEqual(pagina.pedidos[0],
                         ('goto', f'{self.E.BO_URL}/book-the-look/prices', 'domcontentloaded'))

    def test_continues_when_network_never_goes_idle(self):
        pagina = PaginaSimulada(quieta=False)
        salida = self._open(pagina, wait_for='table tbody tr')
        self.assertIn('sigue pidiendo datos', salida)
        self.assertEqual(pagina.pedidos[-1], ('pausa', 4000))  # llegó al final, sin excepción

    def test_continues_when_table_never_shows(self):
        pagina = PaginaSimulada(con_tabla=False)
        salida = self._open(pagina, wait_for='table tbody tr')
        self.assertIn('la tabla no apareció', salida)
        self.assertIn(('red', 'networkidle'), pagina.pedidos)
        self.assertEqual(pagina.pedidos[-1], ('pausa', 4000))

    def test_quiet_screen_prints_nothing(self):
        pagina = PaginaSimulada()
        self.assertEqual(self._open(pagina, wait_for='table tbody tr', settle_ms=3000), '')
        self.assertEqual([p[0] for p in pagina.pedidos], ['goto', 'tabla', 'red', 'pausa'])
        self.assertEqual(pagina.pedidos[-1], ('pausa', 3000))

    def test_no_screen_is_opened_waiting_for_network_idle(self):
        # Ninguna pantalla se abre con goto(..., wait_until="networkidle"): si la red de BO no
        # queda en silencio, esa espera termina en TimeoutError y la corrida no lee nada.
        with open(os.path.join(AQUI, 'export_btl_prices.py'), encoding='utf-8') as f:
            codigo = f.read()
        self.assertIsNone(re.search(r'goto\([^\n]*networkidle', codigo))
        self.assertEqual(len(re.findall(r'\.goto\(', codigo)), 2)  # el login y _open_screen


if __name__ == '__main__':
    unittest.main()
