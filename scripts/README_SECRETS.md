# Secrets requeridos por el workflow (Settings > Secrets and variables > Actions)

| Secret            | Para qué                                   | Ejemplo / nota                         |
|-------------------|--------------------------------------------|----------------------------------------|
| BO_EMAIL          | Login BackOffice (export_bo_csvs.py)       | ya existente                           |
| BO_PASSWORD       | Login BackOffice                           | ya existente                           |
| MP_ACCESS_TOKEN   | API de reportes Mercado Pago (settlement)  | Access Token de PRODUCCIÓN de MP       |
| SII_RUT           | Login sii.cl (Clave Tributaria)            | con DV, ej: 76207028-6                 |
| SII_CLAVE         | Clave Tributaria de ese RUT                | ROTAR si pasó por un chat              |
| SII_RUT_EMPRESA   | RUT de la empresa cuyo RCV se consulta     | default 78107873-5 (OulaLab)           |
| BUK_URL           | Dirección de BUK de la empresa (robot BUK) | https://empresa.buk.cl                 |
| BUK_USUARIO       | Correo del usuario de BUK del robot        | ideal: usuario aparte, solo Contabilidad |
| BUK_CLAVE         | Clave de ese usuario                       | sin doble factor ni Google/Microsoft   |
| INGEST_URL        | Ingesta de la plataforma interna (push_ingest.py) | dirección completa, https://…/api/ingest |
| INGEST_API_KEY    | Clave de esa ingesta                       | la misma de la plataforma; ROTAR si pasó por un chat |

- No commitear credenciales. Todo va como secret.
- export_bo_csvs.py NO se incluye en este paquete: ya está en el repo.
- Robot de BUK (export_buk_centralizacion.py): si BUK pide código, captcha o Google/Microsoft,
  se detiene y deja el diagnóstico en Odoo (diario de Remuneraciones). Nunca los salta.
  El Excel no se sube a GitHub: lo carga en borrador el paso de Odoo.
- Plataforma interna (push_ingest.py): reenvía los CSV de bo_exports/ que reconoce por su nombre
  (BackOffice, Mercado Pago, RCV del SII). Sin INGEST_URL e INGEST_API_KEY no hace nada. No envía
  el Excel de BUK ni nada del banco: esos datos llegan a Odoo por el robot y por el panel.
  De las reservas de inventario, las devoluciones, las reservas Book The Look y el catálogo solo
  envía las columnas de SOLO_COLUMNAS: sin nombre ni correo de la clienta, sin notas, sin montos
  y sin fotos, logos ni enlaces.
- Catálogo de BO: la corrida completa lo exporta (INCLUDE_CATALOG=true) solo para la plataforma
  interna. La carga diaria a Odoo no lo toma: en Odoo el catálogo se sigue cargando a mano.
