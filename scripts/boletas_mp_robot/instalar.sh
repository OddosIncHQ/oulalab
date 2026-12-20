#!/usr/bin/env bash
# Instala el robot de boletas en una VM Debian/Ubuntu: la del puente de WhatsApp o una VM
# propia (ver crear_vm_santiago.sh). Se puede correr de nuevo sin problema. No inicia el
# servicio: primero hay que iniciar sesión en Mercado Pago (npm run login, ver README.md).
#
# Conexión a Odoo: la toma de ODOO_ENV (archivo con ODOO_URL, ODOO_DB, ODOO_LOGIN y
# ODOO_API_KEY, que se borra después de usarlo) o, si no, del .env del puente de WhatsApp.
set -euo pipefail
cd "$(dirname "$0")"

echo "== 1/6 Node 22 y pm2"
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq curl ca-certificates >/dev/null
# Playwright necesita Node 20 o más, con npm. Va antes que novnc porque, en Debian 12, novnc
# trae como dependencia el nodejs de Debian, que es el 18 y viene sin npm. Si ese quedó
# instalado, se quita (con novnc, que vuelve en el paso 2) y se pone Node 22 de NodeSource.
if ! command -v npm >/dev/null || ! node -e 'process.exit(Number(process.versions.node.split(".")[0]) >= 20 ? 0 : 1)' 2>/dev/null; then
  # shellcheck disable=SC2016  # ${Package} y ${Status} son campos de dpkg-query, no de bash
  VIEJOS="$( { dpkg-query -W -f='${Package} ${Status}\n' nodejs nodejs-doc 'libnode*' 2>/dev/null || true; } \
    | awk '$NF == "installed" {print $1}' | tr '\n' ' ')"
  VIEJOS="${VIEJOS% }"
  if [ -n "$VIEJOS" ]; then
    echo "   Quitando el Node.js de Debian (viene sin npm): $VIEJOS"
    # shellcheck disable=SC2086  # una palabra por paquete
    sudo DEBIAN_FRONTEND=noninteractive apt-get purge -y -qq $VIEJOS >/dev/null
  fi
  echo "   Instalando Node.js 22."
  curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash - >/dev/null
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nodejs >/dev/null
  hash -r
fi
if ! command -v npm >/dev/null; then
  echo "No quedó npm instalado: revisa los mensajes de arriba y vuelve a correr este script." >&2
  exit 1
fi
command -v pm2 >/dev/null || sudo npm install -g pm2 >/dev/null
echo "   Node $(node -v) y pm2 listos."

echo "== 2/6 Paquetes del sistema (pantalla virtual y vista remota para iniciar sesión)"
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq xvfb x11vnc novnc websockify fonts-liberation >/dev/null

echo "== 3/6 Navegador y dependencias"
CHROME="$(command -v google-chrome-stable || command -v google-chrome || true)"
if [ -z "$CHROME" ]; then
  echo "   Instalando Google Chrome."
  TMPD="$(mktemp -d)"
  curl -fsSL -o "$TMPD/chrome.deb" https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$TMPD/chrome.deb" >/dev/null
  rm -rf "$TMPD"
  CHROME="$(command -v google-chrome-stable)"
fi
echo "   Chrome: $CHROME"
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --omit=dev --no-audit --no-fund >/dev/null

echo "== 4/6 Memoria"
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
SWAP_MB=$(awk '/SwapTotal/ {print int($2/1024)}' /proc/meminfo)
if [ "$SWAP_MB" -lt 1000 ] && [ "$MEM_MB" -lt 4000 ]; then
  echo "   La VM tiene ${MEM_MB} MB: se agregan 2 GB de swap para Chrome."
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

echo "== 5/6 Configuración (.env)"
if [ ! -f .env ]; then
  cp .env.example .env
  echo "   .env creado."
fi
chmod 600 .env
FUENTE=""
if [ -n "${ODOO_ENV:-}" ] && [ -f "${ODOO_ENV}" ]; then
  FUENTE="$ODOO_ENV"
elif ! grep -q '^ODOO_API_KEY=.\+' .env && [ -f ../whatsapp_web_followup/.env ]; then
  FUENTE=../whatsapp_web_followup/.env
fi
if [ -n "$FUENTE" ]; then
  # Copia la conexión a Odoo sin mostrarla en pantalla.
  node -e '
    const fs = require("fs");
    const [origen, destino] = process.argv.slice(1);
    const leer = (f) => Object.fromEntries(fs.readFileSync(f, "utf8").split("\n")
      .filter((l) => /^[A-Z_]+=/.test(l)).map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1).trim()]));
    const p = leer(origen);
    let t = fs.readFileSync(destino, "utf8");
    for (const k of ["ODOO_URL", "ODOO_DB", "ODOO_LOGIN", "ODOO_API_KEY"]) {
      if (p[k]) t = t.replace(new RegExp("^" + k + "=.*$", "m"), () => k + "=" + p[k]);
    }
    fs.writeFileSync(destino, t);
  ' "$FUENTE" .env
  echo "   Conexión a Odoo copiada desde $FUENTE."
  if [ "$FUENTE" = "${ODOO_ENV:-}" ]; then
    rm -f "$ODOO_ENV"
    echo "   ($ODOO_ENV borrado: la API Key queda solo en .env.)"
  fi
fi
node -e '
  const fs = require("fs");
  const t = fs.readFileSync(".env", "utf8").replace(/^CHROME_PATH=.*$/m, () => "CHROME_PATH=" + process.argv[1]);
  fs.writeFileSync(".env", t);
' "$CHROME"

echo "== 6/6 Arranque automático (pm2 al encender la VM)"
sudo env PATH="$PATH:$(dirname "$(command -v node)")" "$(command -v pm2)" startup systemd -u "$USER" --hp "$HOME" >/dev/null 2>&1 \
  || echo "   (no se pudo registrar pm2 en el arranque; el robot igual funciona)"

echo
if npm run -s probar; then
  echo
  echo "Listo. Siguiente paso: iniciar sesión en Mercado Pago (README.md, \"Iniciar sesión\")."
else
  echo
  echo "Revisa la conexión a Odoo en .env (nano .env) y vuelve a correr: npm run probar" >&2
fi
