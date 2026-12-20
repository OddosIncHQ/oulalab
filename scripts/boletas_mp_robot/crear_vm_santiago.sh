#!/usr/bin/env bash
# Corre en Cloud Shell (no en una VM). Crea una VM pequeña en Santiago de Chile solo para el
# robot de boletas, le copia la conexión a Odoo desde la VM del puente de WhatsApp (sin
# mostrarla en pantalla) e instala el robot. No inicia sesión en Mercado Pago: eso lo haces tú
# después (README.md, "Iniciar sesión").
#
# Uso (en Cloud Shell, con el proyecto de la VM de WhatsApp elegido):
#   git clone -q https://github.com/OddosIncHQ/oulalab.git ~/oulalab 2>/dev/null; cd ~/oulalab && git pull -q && bash scripts/boletas_mp_robot/crear_vm_santiago.sh
#
# Se puede cambiar con variables: VM, ZONA, TIPO, ORIGEN_VM, ORIGEN_ZONA.
set -euo pipefail

VM="${VM:-boletas-mp}"
ZONA="${ZONA:-southamerica-west1-a}"          # Santiago de Chile
TIPO="${TIPO:-e2-small}"                       # 2 GB, la misma clase que wa-odoo
ORIGEN_VM="${ORIGEN_VM:-wa-odoo}"
ORIGEN_ZONA="${ORIGEN_ZONA:-us-central1-f}"
PROYECTO="$(gcloud config get-value project 2>/dev/null || true)"

if [ -z "$PROYECTO" ]; then
  echo "Primero elige el proyecto: gcloud config set project ID_DEL_PROYECTO" >&2
  exit 1
fi

EXISTE=""
if gcloud compute instances describe "$VM" --zone "$ZONA" >/dev/null 2>&1; then
  EXISTE=si
  echo "La VM \"$VM\" ya existe en $ZONA: se termina de instalar el robot en ella."
else
  echo "Se va a crear la VM \"$VM\" ($TIPO, Debian 12, disco de 20 GB) en $ZONA,"
  echo "en el proyecto $PROYECTO. Google la cobra mientras exista; se borra con:"
  echo "  gcloud compute instances delete $VM --zone $ZONA"
  read -r -p "¿Crear la VM? (s/N) " RESPUESTA
  case "$RESPUESTA" in s|S|si|SI|Si|sí|Sí) ;; *) echo "Cancelado."; exit 0 ;; esac
fi

# La llave SSH de Cloud Shell tiene clave: se pide una sola vez para todo el script.
TMP=""
AGENTE_PROPIO=""
limpiar() {
  [ -n "$TMP" ] && rm -f "$TMP"
  [ -n "$AGENTE_PROPIO" ] && ssh-agent -k >/dev/null 2>&1
  return 0
}
trap limpiar EXIT
if [ -f "$HOME/.ssh/google_compute_engine" ]; then
  set +e
  ssh-add -l >/dev/null 2>&1
  AGENTE=$?
  set -e
  if [ "$AGENTE" -eq 2 ]; then
    eval "$(ssh-agent -s)" >/dev/null
    AGENTE_PROPIO=si
  fi
  if [ "$AGENTE" -ne 0 ]; then
    echo "Escribe la clave de tu llave SSH (una sola vez; no se ve al escribir):"
    ssh-add "$HOME/.ssh/google_compute_engine"
  fi
fi

echo "== 1/4 Creando la VM"
if [ -n "$EXISTE" ]; then
  echo "   Ya existe: se usa la que hay."
else
  gcloud compute instances create "$VM" --zone "$ZONA" --machine-type "$TIPO" \
    --image-family debian-12 --image-project debian-cloud --boot-disk-size 20GB --quiet >/dev/null
  echo "   Creada."
fi

echo "== 2/4 Esperando que la VM acepte conexiones"
LISTA=""
for _ in $(seq 1 30); do
  if gcloud compute ssh "$VM" --zone "$ZONA" --quiet --command true >/dev/null 2>&1; then
    LISTA=si
    break
  fi
  sleep 10
done
if [ -z "$LISTA" ]; then
  echo "La VM no respondió en 5 minutos. Vuelve a correr este script en un rato." >&2
  exit 1
fi

echo "== 3/4 Copiando la conexión a Odoo desde $ORIGEN_VM (sin mostrarla)"
TMP="$(mktemp)"
gcloud compute ssh "$ORIGEN_VM" --zone "$ORIGEN_ZONA" --quiet \
  --command 'grep -E "^ODOO_(URL|DB|LOGIN|API_KEY)=" ~/oulalab/scripts/whatsapp_web_followup/.env' > "$TMP"
if [ "$(grep -c '^ODOO_' "$TMP")" -lt 4 ]; then
  echo "No encontré la conexión a Odoo en $ORIGEN_VM (~/oulalab/scripts/whatsapp_web_followup/.env)." >&2
  exit 1
fi
gcloud compute scp "$TMP" "$VM":odoo.env --zone "$ZONA" --quiet >/dev/null
rm -f "$TMP"

echo "== 4/4 Instalando el robot en $VM"
if ! gcloud compute ssh "$VM" --zone "$ZONA" --quiet -- -t \
  'sudo apt-get update -qq && sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq git >/dev/null \
   && (test -d ~/oulalab || git clone -q https://github.com/OddosIncHQ/oulalab.git ~/oulalab) \
   && cd ~/oulalab && git pull -q && cd scripts/boletas_mp_robot && ODOO_ENV="$HOME/odoo.env" ./instalar.sh'; then
  echo >&2
  echo "La instalación no terminó (el error está arriba). Este script se puede correr de nuevo:" >&2
  echo "usa la VM que ya existe y retoma la instalación." >&2
  exit 1
fi

echo
echo "Listo. Para iniciar sesión en Mercado Pago (mejor mañana, una sola vez), en Cloud Shell:"
echo "  echo \"Abre: https://8080-\$WEB_HOST\" ; gcloud compute ssh $VM --zone $ZONA -- -L 8080:localhost:6080 -t 'cd ~/oulalab/scripts/boletas_mp_robot && npm run login && pm2 start index.js --name boletas-mp --time && pm2 save'"
