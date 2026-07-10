# Deploy Fantasssup on Render + Neon

This setup keeps hosting free by using Render's free web service tier and Neon's free Postgres tier. The app still works locally with JSON files; it switches to Neon only when `DATABASE_URL` is set.

## 1. Create the Neon database

1. Go to https://neon.com and create a free account.
2. Create a new project.
3. Copy the pooled connection string if Neon offers one. It should look like:
   `postgresql://...neon.tech/...?...sslmode=require`

Keep this as `DATABASE_URL`.

## 2. Push the app to GitHub

Create a GitHub repository and push this folder.

## 3. Create the Render web service

1. Go to https://render.com and create a free account.
2. Click **New** -> **Web Service**.
3. Connect the GitHub repository.
4. Use these settings:
   - Runtime: `Python 3`
   - Build command: `pip install -r requirements.txt`
   - Start command: `gunicorn --workers 1 --threads 1 --timeout 120 app:app`

Use one worker because the app writes a single shared state document.

## 4. Add environment variables on Render

Set these under **Environment**:

```text
DATABASE_URL=your-neon-connection-string
FANTACYCLING_ADMIN_PASSWORD=choose-a-real-password
FANTACYCLING_SECRET_KEY=generate-a-long-random-string
FANTACYCLING_TIMEZONE=Europe/Rome
```

For `FANTACYCLING_SECRET_KEY`, any long random value is fine.

## 5. First launch

Open the Render URL after deploy. On first load, the app seeds Neon from the bundled spreadsheet/data files. After that, saved auctions, formations, scoring, and editions live in Neon.

## Notes

- PCS fetching runs from Render's servers, not your laptop.
- Render free services may sleep when idle. The first request after sleep can be slow, but data remains in Neon.
- If you ever remove `DATABASE_URL`, the app goes back to local JSON file storage.
