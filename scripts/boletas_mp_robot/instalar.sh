#!/usr/bin/env bash
# Instala el robot de boletas en la VM de Google Cloud (Debian/Ubuntu), junto al puente de
# WhatsApp. Se puede correr de nuevo sin problema. No inicia el servicio: primero hay que
# iniciar sesión en Mercado Pago (npm run login, ver README.md).
set -euo pipefail
cd "$(dirname "$0")"

echo "== 1/5 Paquetes del sistema (pantalla virtual y vista remota para iniciar sesión)"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xvfb x11vnc novnc websockify fonts-liberation >/dev/null

echo "== 2/5 Node y pm2"
if ! command -v node >/dev/null; then
  echo "   Falta Node.js: instálalo como en el README del puente de WhatsApp." >&2
  exit 1
fi
node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 18 ? 0 : 1)' \
  || { echo "   Se necesita Node 18 o más nuevo." >&2; exit 1; }
command -v pm2 >/dev/null || sudo npm install -g pm2 >/dev/null

echo "== 3/5 Navegador y dependencias"
CHROME="$(command -v google-chrome-stable || command -v google-chrome || true)"
if [ -n "$CHROME" ]; then
  echo "   Usa el Google Chrome que ya está instalado ($CHROME)."
  PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --omit=dev --no-audit --no-fund >/dev/null
else
  echo "   No hay Google Chrome: se instala el Chromium de Playwright."
  npm ci --omit=dev --no-audit --no-fund >/dev/null
  sudo npx playwright install-deps chromium >/dev/null
  npx playwright install chromium >/dev/null
fi

echo "== 4/5 Memoria"
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
SWAP_MB=$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$SWAP_MB" -lt 1000 ] && [ "$MEM_MB" -lt 4000 ]; then
  echo "   La VM tiene ${MEM_MB} MB y ahora corren dos navegadores: se agregan 2 GB de swap."
  if [ ! -f /swapfile ]; then
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile >/dev/null
  fi
  sudo swapon /swapfile 2>/dev/null || true
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
else
  echo "   ${MEM_MB} MB de RAM y ${SWAP_MB} MB de swap: OK."
fi

echo "== 5/5 Configuración (.env)"
if [ ! -f .env ]; then
  cp .env.example .env
  chmod 600 .env
  PUENTE=../whatsapp_web_followup/.env
  if [ -f "$PUENTE" ]; then
    # Copia la conexión a Odoo del puente (sin mostrarla en pantalla).
    node -e '
      const fs = require("fs");
      const [origen, destino] = process.argv.slice(1);
      const leer = (f) => Object.fromEntries(fs.readFileSync(f, "utf8").split("\n")
        .filter((l) => /^[A-Z_]+=/.test(l)).map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]));
      const p = leer(origen);
      let t = fs.readFileSync(destino, "utf8");
      for (const k of ["ODOO_URL", "ODOO_DB", "ODOO_LOGIN", "ODOO_API_KEY"]) {
        if (p[k]) t = t.replace(new RegExp("^" + k + "=.*$", "m"), () => k + "=" + p[k]);
      }
      fs.writeFileSync(destino, t);
    ' "$PUENTE" .env
    echo "   .env creado con la conexión a Odoo del puente de WhatsApp."
  else
    echo "   .env creado: completa ODOO_DB, ODOO_LOGIN y ODOO_API_KEY (nano .env)."
  fi
  node -e '
    const fs = require("fs");
    const t = fs.readFileSync(".env", "utf8").replace(/^CHROME_PATH=.*$/m, () => "CHROME_PATH=" + (process.argv[1] || ""));
    fs.writeFileSync(".env", t);
  ' "$CHROME"
else
  echo "   .env ya existe: no se toca."
fi

echo
if npm run -s probar; then
  echo
  echo "Listo. Siguiente paso: iniciar sesión en Mercado Pago (README.md, \"Iniciar sesión\")."
else
  echo
  echo "Revisa la conexión a Odoo en .env (nano .env) y vuelve a correr: npm run probar" >&2
fi
