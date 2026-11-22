# Running your own alert server

Wattchdog devices check in with an alert service every minute, and the service emails you when the
check-ins stop. The app uses the free [healthchecks.io](https://healthchecks.io/) service by default.
**That is the easiest choice: there is nothing to install or maintain.**

If you'd rather run the alert service yourself, Wattchdog also works with your own copy of
[Healthchecks](https://github.com/healthchecks/healthchecks), the open-source software behind
healthchecks.io. This guide sets one up on a small cloud server, then connects the Wattchdog app
to it with the app's **Custom server** option.

You're then responsible for keeping the server running, updated and backed up. While it's down,
nobody gets alerts. See the [Healthchecks self-hosting docs](https://healthchecks.io/docs/self_hosted/)
for updates, backups and other options.

## What you need

- **A Linux server with a public IP address.** A small cloud server is plenty: 1 CPU, 1 GB of memory
  and 25 GB of disk. These steps assume Ubuntu 24.04 with
  [Docker Engine and the Compose plugin](https://docs.docker.com/engine/install/ubuntu/) installed.
- **A domain name with a DNS `A` record** pointing a name such as `alerts.example.com` at the server.
  If your DNS provider offers a proxy (for example Cloudflare's orange cloud), turn it off for this
  name. The server must present its own certificate (see below).
- **An email-sending (SMTP) service** for the alert emails, for example Amazon SES, Postmark or
  Resend. You'll need its SMTP host, port, user name and password, and a "from" address it allows.
  Many cloud providers block outgoing ports 25, 465 and 587. Use another port if your email service
  offers one (Amazon SES also listens on 2587).

## Two requirements of the Wattchdog device

1. **HTTPS with a Let's Encrypt certificate.** To keep the firmware small, the device only trusts a few
   certificate authorities: Let's Encrypt (ISRG Root X1 and X2) and Sectigo/USERTrust. The setup below
   uses [Caddy](https://caddyserver.com/), which gets and renews a Let's Encrypt certificate
   automatically. The app checks this when you connect and warns you if the device wouldn't trust the
   server.
2. **A check-in address of at most 200 characters, starting with `https://`.** The `PING_ENDPOINT`
   setting below gives addresses like `https://alerts.example.com/ping/<check id>`. That's well under
   the limit.

## 1. Open the firewall

Allow SSH, HTTP (for the certificate) and HTTPS:

```sh
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

## 2. Create the files

Make a folder for the server and put three files in it:

```sh
sudo mkdir -p /opt/healthchecks && cd /opt/healthchecks
```

**`docker-compose.yml`**

```yaml
services:
  db:
    image: postgres:16-alpine
    restart: unless-stopped
    volumes:
      - db-data:/var/lib/postgresql/data
    environment:
      POSTGRES_DB: hc
      POSTGRES_PASSWORD: ${DB_PASSWORD}

  web:
    image: healthchecks/healthchecks:v5.0.3
    restart: unless-stopped
    env_file: .env
    depends_on:
      - db
    # Wait for the database, then start Healthchecks (web app + alert sender).
    command: bash -c 'while !</dev/tcp/db/5432; do sleep 1; done; /opt/healthchecks/run.sh'

  caddy:
    image: caddy:2.11.9-alpine
    restart: unless-stopped
    ports:
      - "80:80"
      - "443:443"
    environment:
      DOMAIN: ${DOMAIN}
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy-data:/data
      - caddy-config:/config
    depends_on:
      - web

volumes:
  db-data:
  caddy-data:
  caddy-config:
```

**`Caddyfile`**

```
{$DOMAIN} {
	# Use only Let's Encrypt (Caddy may otherwise fall back to another authority,
	# which the Wattchdog device doesn't trust).
	tls {
		issuer acme {
			dir https://acme-v02.api.letsencrypt.org/directory
		}
	}
	reverse_proxy web:8000
}
```

**`.env`**: replace every value in angle brackets.

```sh
# Your server's name
DOMAIN=<alerts.example.com>
SITE_ROOT=https://<alerts.example.com>
PING_ENDPOINT=https://<alerts.example.com>/ping/
ALLOWED_HOSTS=<alerts.example.com>
RP_ID=<alerts.example.com>
SITE_NAME=My Alerts
SECURE_PROXY_SSL_HEADER=HTTP_X_FORWARDED_PROTO,https
DEBUG=False

# Generate each of these with:  openssl rand -base64 48 | tr -d '/+=' | cut -c1-50
SECRET_KEY=<long random value>
DB_PASSWORD=<another long random value>

# Database (the "db" service above)
DB=postgres
DB_HOST=db
DB_PORT=5432
DB_NAME=hc
DB_USER=postgres

# Email (from your SMTP service)
DEFAULT_FROM_EMAIL=<alerts@example.com>
EMAIL_HOST=<smtp.example.com>
EMAIL_PORT=<587>
EMAIL_HOST_USER=<smtp user name>
EMAIL_HOST_PASSWORD=<smtp password>
EMAIL_USE_TLS=True
EMAIL_USE_VERIFICATION=True

# Who can create accounts. Leave True until you've signed up (step 4), then set False.
REGISTRATION_OPEN=True

# Wattchdog only needs email alerts. Turning off integrations you don't use reduces what
# the server can be made to do. Remove a line to turn that integration back on.
WEBHOOKS_ENABLED=False
APPRISE_ENABLED=False
SHELL_ENABLED=False
MATTERMOST_ENABLED=False
MSTEAMS_ENABLED=False
OPSGENIE_ENABLED=False
PAGERTREE_ENABLED=False
PD_ENABLED=False
PROMETHEUS_ENABLED=False
ROCKETCHAT_ENABLED=False
SLACK_ENABLED=False
SPIKE_ENABLED=False
VICTOROPS_ENABLED=False
ZULIP_ENABLED=False
INTEGRATIONS_ALLOW_PRIVATE_IPS=False
```

Make the `.env` file readable only by its owner, because it holds passwords:

```sh
sudo chmod 600 .env
```

## 3. Start it

```sh
sudo docker compose up -d
sudo docker compose logs -f
```

Within a minute Caddy logs that it obtained a certificate. Press Ctrl+C to stop following the logs.
The containers keep running. Open `https://<alerts.example.com>` in a browser: you should see the
Healthchecks home page with a padlock.

## 4. Create your account

1. On the website click **Sign Up** and enter your email address. Open the sign-in link it emails you.
   This also proves the email settings work.
2. If only you (and people you set up yourself) should have accounts, set `REGISTRATION_OPEN=False`
   in `.env` and run `sudo docker compose up -d` again.
3. Optional but recommended: under **Account Settings**, turn on two-factor authentication.

## 5. Connect the Wattchdog app

1. On your server's website, open your project and click **Settings**. Under **API Access**, click
   **Create API key** and copy the regular key, not the read-only one.
2. In the Wattchdog app, click **Alerts…** and choose **A custom server**.
3. Enter `https://<alerts.example.com>` as the server address, paste the API key and click **Connect**.
4. Plug each Wattchdog device into the computer by USB once. The app gives it its new check-in
   address.
5. Click **Send test alert**. You should get a DOWN email, then an UP email within about a minute.

To go back to healthchecks.io later, click **Alerts… → Turn off alerts**, choose healthchecks.io,
connect, and plug each device in by USB once again.
