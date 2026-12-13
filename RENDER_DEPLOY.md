# Deploy the Django API to Render

The Render blueprint is at the repository root in `backend/render.yaml` (the root of this Git repository). Connect the Git repository to Render and choose **New > Blueprint Instance**, selecting `backend/render.yaml` if prompted for the Blueprint file path. The blueprint creates a Python web service, PostgreSQL database, and persistent disk for provider photos and private KYC documents. The repository's `.python-version` and Blueprint `PYTHON_VERSION` setting pin Python 3.13 to avoid Render selecting a newer version that may not have compatible wheels for all dependencies.

If you created a plain **Web Service** instead, it will not automatically apply this Blueprint's `buildCommand` and `rootDir`. Either create a Blueprint Instance from `backend/render.yaml`, or set the existing service's Root Directory to `backend`, Build Command to `pip install -r requirements.txt && python manage.py collectstatic --noinput && python manage.py migrate --noinput`, and Start Command to `gunicorn pwanieco_project.wsgi:application --bind 0.0.0.0:$PORT --workers 1 --timeout 120`. Add `DATABASE_URL` for a Render PostgreSQL database and the environment variables from the Blueprint in the service settings. The log shows the root directory is currently the repo root, so the immediate cause is the service configuration, not a missing backend requirements file.

The current Blueprint attaches a persistent disk and therefore requires a paid web service. Free Render web services cannot attach disks. If you need a Free web service, remove the `disk` block and set `RENDER_DISK_PATH` to empty; provider photos and KYC documents will be lost on restarts and redeploys. For production use, keep persistent file storage and use a paid service or migrate uploads to object storage.

## If you created the web service manually instead of via Blueprint

`requirements.txt` and `.python-version` live in `server/`, while the Django
project (`pwanieco_project`, `manage.py`) lives in `server/backend/`. Set the
service fields exactly like this, otherwise gunicorn fails with
`ModuleNotFoundError: No module named 'pwanieco_project'`:

| Field | Value |
| --- | --- |
| Root Directory | `server` |
| Build Command | `pip install -r requirements.txt && python backend/manage.py collectstatic --noinput && python backend/manage.py migrate --noinput` |
| Start Command | `gunicorn --chdir backend pwanieco_project.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --timeout 120` |

The `--chdir backend` is essential: without it gunicorn starts in `server/`,
where the `pwanieco_project` package is not importable. (`migrate` is in the
build command here because a manually created service has no pre-deploy
command; the Blueprint at the repo root uses `preDeployCommand` instead.)

## Before deploying

1. Push this repository to a Git host connected to Render.
2. In Render, create a Blueprint Instance from the repository and review the resources and costs shown by Render.
3. Fill the environment values marked as dashboard-only (`sync: false`) before the first deploy:
   - `APP_URL`: the deployed frontend origin, such as `https://your-frontend.example` (no trailing slash).
   - `CORS_ALLOWED_ORIGINS`: comma-separated frontend origins, if there is more than one.
   - `CSRF_TRUSTED_ORIGINS`: the same origins with `https://` (comma-separated when needed).
   - `PWANIECO_ADMIN_PASSCODE`: a strong one-time code used by the admin bootstrap flow.
   - `HUGGINGFACE_API_TOKEN`: optional; AI endpoints have local fallbacks.
   - `MPESA_CONSUMER_KEY`, `MPESA_CONSUMER_SECRET`, `MPESA_PASSKEY`: Daraja credentials. The blueprint defaults `MPESA_ENV` to `sandbox`.
   - `MPESA_CALLBACK_URL`: the public callback endpoint, normally `https://<service>.onrender.com/api/mpesa/callback/`.
   - `UNSPLASH_ACCESS_KEY`: server-side Unsplash API key (access key). Powers `GET /api/images/unsplash-search/` (provider role required) and the `backfill_unsplash_images` command. Never put this in the frontend. Without it, photo search returns `503` and experiences fall back to local `/images/*.webp` demo images.
   - `PWANIECO_DEMO_PASSWORD`: optional shared password for the accounts created by `seed_pwanieco`. When set, it replaces the built-in demo passwords (which are public in the source). Required if you seed a public-facing demo database.
4. Deploy. Render runs migrations before starting Gunicorn. The service health check is `/api/health/`.

Render generates `DJANGO_SECRET_KEY` and `MPESA_CALLBACK_TOKEN`, and injects the PostgreSQL connection string as `DATABASE_URL`. Keep secret values in Render environment settings; do not commit them to the repository.

If a real API token was previously committed in `.env.example`, revoke or rotate it with its provider. Removing it from the current file does not erase it from older Git history.

## After deploy

- Open `https://<service>.onrender.com/` for API information and `/api/docs/` for Swagger.
- Register the first account and use the admin bootstrap endpoint with `PWANIECO_ADMIN_PASSCODE` to claim administrator access.
- Do not run `python manage.py seed_pwanieco` on a public production database unless `PWANIECO_DEMO_PASSWORD` is set to a strong value first; otherwise the demo accounts use the built-in public passwords from the source.
- To populate demo listings and photos on a fresh deploy, open the service's Render Shell and run, from the service root directory:
  - `python backend/manage.py seed_pwanieco` — creates demo providers/experiences/bookings. Experience images are filled from Unsplash (hub + category match) when `UNSPLASH_ACCESS_KEY` is set, otherwise the seed's local `/images/*.webp` fallbacks are used.
  - `python backend/manage.py backfill_unsplash_images` — fills any experience still missing an image from Unsplash. Add `--dry-run` to preview, `--limit N` to cap the count. Safe to re-run; already-seeded databases just get their missing images filled.
- Set the frontend API base URL to the service origin and configure the same frontend origin in the CORS and CSRF environment variables above.
- Change `MPESA_ENV` to `production` only after configuring live Daraja credentials and a reachable callback URL in the Safaricom portal.

The persistent disk keeps KYC uploads and profile photos across deploys. It is mounted at `/var/data`; the app stores them in its `private_kyc` and `media` subfolders.
