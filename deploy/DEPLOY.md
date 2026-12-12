# Deploy to the droplet

```bash
# 1. Copy project to the droplet
scp -r moontower-hub root@<droplet>:/opt/moontower-hub
cd /opt/moontower-hub

# 2. Python env
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# 3. Config — fill in the two secrets locally on the droplet
cp .env.example .env && cp tenants.example.json tenants.json
nano .env    # SPACES_KEY / SPACES_SECRET (API > Spaces Keys)
             # DO_API_TOKEN (API > Tokens, genai read scope)

# 4. Service
cp deploy/moontower-hub.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now moontower-hub
journalctl -u moontower-hub -f   # watch it start

# 5. nginx + DNS
cp deploy/hub.nginx.conf /etc/nginx/sites-available/hub.example.com
ln -s /etc/nginx/sites-available/hub.example.com /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
# Cloudflare DNS: proxied A/CNAME record for the hub hostname -> droplet (same as your other subdomains)

# 6. Verify
curl https://hub.example.com/.well-known/oauth-protected-resource
```

Reminder: Keycloak audience mapper must be updated to
https://hub.example.com/mcp before tokens will validate
(Client scopes > kb:read > Mappers > hub-audience).
