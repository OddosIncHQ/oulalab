# -*- coding: utf-8 -*-
"""1.7.0: modo asistido (asistente del iPad).

Mercado Pago no acepta que el robot inicie sesión desde servidores en la nube, así que las
boletas se emiten desde el iPad. El robot que seguía en "ensayo" (el modo con que se instaló)
pasa a "asistido"; los demás modos se respetan.
"""


def migrate(cr, version):
    cr.execute("UPDATE oulalab_boleta_robot SET modo = 'asistido' WHERE modo = 'ensayo'")
