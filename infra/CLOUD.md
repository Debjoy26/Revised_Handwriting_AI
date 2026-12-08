# Hostinger split deploy
#
# Backend -> Hostinger VPS (Docker, this file):
#   DOMAIN=api.example.com FRONTEND_URL=https://app.example.com \
#     docker compose -f compose.vps.yaml up -d --build
#   VPS Caddy/Nginx terminates TLS for api.example.com and proxies to backend:8000.
#   Keep ../models on the VPS (read-only mount), never in the image.
#
# Frontend -> Hostinger cloud (static):
#   cd frontend && VITE_API_BASE=https://api.example.com npm run build
#   Upload frontend/dist/ to the cloud site. No server code there.
#   Set VITE_API_BASE once per environment; rebuild to change it.
