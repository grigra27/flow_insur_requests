#!/bin/bash
set -e

# Wait for database
if [ "$DB_ENGINE" = "django.db.backends.postgresql" ]; then
    echo "Waiting for PostgreSQL..."
    until pg_isready -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER"; do
        sleep 1
    done
    echo "PostgreSQL is ready!"
fi

# Run migrations
echo "Running migrations..."
python manage.py migrate --noinput

# Collect static files
echo "Collecting static files..."
python manage.py collectstatic --noinput

# Run Django deployment checks (logs warnings/errors but does not block boot)
echo "Running Django deployment checks..."
python manage.py check --deploy || echo "WARNING: deploy checks reported issues — review output above"

# Optionally create superuser or run other management commands here

# Execute the main command (gunicorn)
if [[ "${1:-}" == gunicorn ]]; then
    case "${FLOW_MAIL_ENABLED:-false}" in
        true|True|TRUE|1|yes|on)
            # Bound large previews below the proxy timeout. Keep the legacy
            # worker settings on hosts where mail is disabled.
            set -- "$@" --timeout 120
            ;;
    esac
fi
exec "$@"
