# Secrets requeridos por el workflow (Settings > Secrets and variables > Actions)

| Secret            | Para qué                                   | Ejemplo / nota                         |
|-------------------|--------------------------------------------|----------------------------------------|
| BO_EMAIL          | Login BackOffice (export_bo_csvs.py)       | ya existente                           |
| BO_PASSWORD       | Login BackOffice                           | ya existente                           |
| MP_ACCESS_TOKEN   | API de reportes Mercado Pago (settlement)  | Access Token de PRODUCCIÓN de MP       |
| SII_RUT           | Login sii.cl (Clave Tributaria)            | con DV, ej: 76207028-6                 |
| SII_CLAVE         | Clave Tributaria de ese RUT                | ROTAR si pasó por un chat              |
| SII_RUT_EMPRESA   | RUT de la empresa cuyo RCV se consulta     | default 78107873-5 (OulaLab)           |

- No commitear credenciales. Todo va como secret.
- export_bo_csvs.py NO se incluye en este paquete: ya está en el repo.
