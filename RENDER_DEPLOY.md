# Deploy the Django API to Render

The Render blueprint is at the repository root in `render.yaml`. Connect the Git repository to Render and choose **New > Blueprint Instance**. The blueprint creates a Python web service, PostgreSQL database, and persistent disk for provider photos and private KYC documents.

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
4. Deploy. Render runs migrations before starting Gunicorn. The service health check is `/api/health/`.

Render generates `DJANGO_SECRET_KEY` and `MPESA_CALLBACK_TOKEN`, and injects the PostgreSQL connection string as `DATABASE_URL`. Keep secret values in Render environment settings; do not commit them to the repository.

If a real API token was previously committed in `.env.example`, revoke or rotate it with its provider. Removing it from the current file does not erase it from older Git history.

## After deploy

- Open `https://<service>.onrender.com/` for API information and `/api/docs/` for Swagger.
- Register the first account and use the admin bootstrap endpoint with `PWANIECO_ADMIN_PASSCODE` to claim administrator access.
- Do not run `python manage.py seed_pwanieco` on a public production database: its demo accounts use fixed public passwords.
- Set the frontend API base URL to the service origin and configure the same frontend origin in the CORS and CSRF environment variables above.
- Change `MPESA_ENV` to `production` only after configuring live Daraja credentials and a reachable callback URL in the Safaricom portal.

The persistent disk keeps KYC uploads and profile photos across deploys. It is mounted at `/var/data`; the app stores them in its `private_kyc` and `media` subfolders.
