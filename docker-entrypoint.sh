#!/bin/sh
# Entrypoint commun aux services Python : lit les secrets Swarm (/run/secrets), construit
# les variables d'environnement dérivées, puis remplace le shell par la commande (CMD)
# pour que l'application soit PID 1 et reçoive le SIGTERM de `docker stop`.
set -eu

DB_PASSWORD=$(cat /run/secrets/db_password)
export DATABASE_URL="postgresql://${DB_USER}:${DB_PASSWORD}@${DB_HOST}:5432/${DB_NAME}"
DISCORD_CLIENT_SECRET=$(cat /run/secrets/discord_client_secret)
JWT_SECRET=$(cat /run/secrets/jwt_secret)
export DISCORD_CLIENT_SECRET JWT_SECRET
# Optionnel : sans ce secret, la suppression de compte reste désactivée.
if [ -f /run/secrets/deletion_service_tokens ]; then
  DELETION_SERVICE_TOKENS=$(cat /run/secrets/deletion_service_tokens)
  export DELETION_SERVICE_TOKENS
fi

until prisma migrate deploy; do
  echo "DB pas prête, nouvel essai dans 2s..."
  sleep 2
done

exec "$@"
