#!/bin/bash
# Publica (o actualiza) simagen. Se puede lanzar las veces que haga falta; nunca toca los datos
# (la base SBD embebida y las imágenes selladas viven en /srv/simagen/datos, del usuario «simagen»).
#   sudo bash despliegue/desplegar.sh
# Antes: el motor compilado (bash motor/compilar.sh) y los modelos instalados (python3 instalar.py).
set -euo pipefail

DOMINIO=simagen.serenaesteve.com
IP_SERVIDOR=82.165.244.40
PUERTO=8116
ORIGEN=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
DIR=$ORIGEN/despliegue

# 0. Lo que necesita: los paquetes de Python, el motor, los modelos y el modelo de lenguaje
for mod in cryptography PIL numpy onnxruntime; do
  python3 -c "import $mod" 2>/dev/null || { echo "✕ falta el módulo $mod de Python" >&2; exit 1; }
done
[ -x "$ORIGEN/motor/bin/sd-cli" ] || { echo "✕ falta motor/bin/sd-cli: bash motor/compilar.sh" >&2; exit 1; }
for f in sd_turbo.f16.gguf taesd.safetensors ampliador-x4.onnx nsfw/model.onnx; do
  [ -f "$ORIGEN/modelos/$f" ] || { echo "✕ falta modelos/$f: python3 instalar.py" >&2; exit 1; }
done
ollama list | grep "^qwen2.5:3b" >/dev/null || { echo "✕ falta qwen2.5:3b en Ollama: ollama pull qwen2.5:3b" >&2; exit 1; }

# 1. El usuario y las carpetas: código y modelos de root y solo lectura; los datos, solo de «simagen»
id simagen >/dev/null 2>&1 || useradd --system --home-dir /srv/simagen --shell /usr/sbin/nologin simagen
install -d -o root -g simagen -m 750 /srv/simagen /srv/simagen/app /srv/simagen/app/motor /srv/simagen/modelos
install -d -o simagen -g simagen -m 700 /srv/simagen/datos
rsync -a --delete --chown=root:simagen --chmod=D750,F640 --exclude __pycache__ \
  "$ORIGEN/servidor.py" "$ORIGEN/api" "$ORIGEN/sbd" "$ORIGEN/web" /srv/simagen/app/
rsync -a --delete --chown=root:simagen --chmod=D750,F750 "$ORIGEN/motor/bin" /srv/simagen/app/motor/
rsync -a --delete --chown=root:simagen --chmod=D750,F640 --exclude originales --exclude '*.tmp' \
  "$ORIGEN/modelos/" /srv/simagen/modelos/

# 2. El servicio (crea la base y aplica las migraciones al arrancar)
install -m 644 "$DIR/simagen.service" /etc/systemd/system/simagen.service
systemctl daemon-reload
systemctl enable simagen.service >/dev/null 2>&1
systemctl restart simagen.service
sleep 2
systemctl is-active simagen.service
echo "Servicio: $(curl -s -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:$PUERTO/api/estado) en /api/estado"

# 3. Apache en el 80 (redirección y Let's Encrypt)
install -m 644 "$DIR/simagen.conf" /etc/apache2/sites-available/simagen.conf
a2ensite -q simagen.conf

IP_DOMINIO=$(dig +short A "$DOMINIO" @1.1.1.1 | tail -1)
IPV6_DOMINIO=$(dig +short AAAA "$DOMINIO" @1.1.1.1 | tail -1)
if [ "$IP_DOMINIO" != "$IP_SERVIDOR" ] || [ -n "$IPV6_DOMINIO" ]; then
  apache2ctl -t 2>&1 | tail -1 && systemctl reload apache2
  echo "FALTA EL DNS: $DOMINIO apunta a ${IP_DOMINIO:-nada}${IPV6_DOMINIO:+ y a la IPv6 $IPV6_DOMINIO}; tiene que ser un A con $IP_SERVIDOR y sin AAAA."
  exit 0
fi
apache2ctl -t 2>&1 | tail -1
systemctl reload apache2
if [ ! -e "/etc/letsencrypt/live/$DOMINIO/fullchain.pem" ]; then
  certbot certonly --webroot -w /var/www/acme -d "$DOMINIO" --non-interactive --keep-until-expiring --deploy-hook "systemctl reload apache2"
fi

# 4. HTTPS
install -m 644 "$DIR/simagen-ssl.conf" /etc/apache2/sites-available/simagen-ssl.conf
a2ensite -q simagen-ssl.conf
apache2ctl -t 2>&1 | tail -1
systemctl reload apache2
sleep 1
echo "Publicado: https://$DOMINIO → $(curl -s -o /dev/null -m 10 --resolve "$DOMINIO:443:$IP_SERVIDOR" -w '%{http_code}' "https://$DOMINIO/")"
