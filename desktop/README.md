# Zhige Desktop Shell

This is a lightweight wrapper around a running Zhige server. It does not embed
PostgreSQL, pgvector, Redis, Neo4j, or an offline model runtime.

```powershell
cd desktop
npm install
$env:ZHIGE_DESKTOP_URL='http://127.0.0.1:8000'
npm start
```

`scripts/launch_desktop.ps1` provides an Edge app-mode fallback when Electron
dependencies are not installed.
