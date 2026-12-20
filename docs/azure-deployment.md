# Deploy CloudPulse on Azure (Azure for Students)

This puts the whole stack on **one Azure Linux VM** with a free Azure domain name and automatic
HTTPS. The app is the same as on your laptop; Caddy is added as the public entrance.

```
Browser ──HTTPS──▶ Azure VM (Ubuntu, Docker Compose)
                    Caddy :443 ──▶ frontend (nginx) ──/api──▶ backend ──▶ PostgreSQL
                                                            Kafka ◀── collector ◀── Prometheus ◀── Node Exporter
```

Only ports 22 (SSH), 80 and 443 are open to the internet. PostgreSQL, Kafka, Prometheus,
Mailpit and the backend are reachable only from inside the VM.

**Cost:** a `Standard_B2s` VM (2 vCPU, 4 GB RAM) uses roughly $30–40 a month of the
$100 Azure for Students credit. Stop the VM when you don't need it (step 10). Azure for
Students needs no credit card; when the credit runs out, resources stop instead of billing you.

You need: Azure for Students activated with your college email
(https://azure.microsoft.com/free/students), and about 30 minutes.

---

## 1. Create the VM

In https://portal.azure.com: **Virtual machines → Create → Azure virtual machine**.

| Field | Value |
|---|---|
| Subscription | Azure for Students |
| Resource group | **Create new** → `cloudpulse-rg` |
| Virtual machine name | `cloudpulse-vm` |
| Region | One your subscription allows, close to you (e.g. *Central India*). If a region is refused, pick another. |
| Image | **Ubuntu Server 24.04 LTS - x64 Gen2** |
| Size | **Standard_B2s** (2 vCPU, 4 GiB). Smaller sizes run out of memory. |
| Authentication type | **SSH public key** |
| Username | `azureuser` |
| SSH public key source | Generate new key pair, key name `cloudpulse-key` |
| Public inbound ports | **Allow selected ports** → **SSH (22), HTTP (80), HTTPS (443)** |

Leave the other tabs at their defaults and click **Review + create → Create**. When asked,
click **Download private key and create resource** and keep the `cloudpulse-key.pem` file
(save it outside OneDrive, e.g. `C:\Users\<you>\.ssh\`).

## 2. Give it a free domain name

Open the VM → **Overview** → next to **DNS name** click **Not configured** → enter a label such
as `cloudpulse-demo` → **Save**.

Your site address becomes:

```
cloudpulse-demo.<region>.cloudapp.azure.com
```

The exact name is shown on the VM's Overview page as **DNS name**. Copy it; it is your `DOMAIN`.

> Own domain instead? Create an **A record** pointing to the VM's public IP, and use that
> name as `DOMAIN` in step 5.

## 3. Connect to the VM

On your laptop (PowerShell or Git Bash):

```bash
ssh -i C:/Users/<you>/.ssh/cloudpulse-key.pem azureuser@<DOMAIN>
```

Type `yes` the first time. If SSH complains that the key's permissions are too open
(Windows), run once in PowerShell:
`icacls C:\Users\<you>\.ssh\cloudpulse-key.pem /inheritance:r /grant:r "$($env:USERNAME):R"`

## 4. Install Docker and get the code

On the VM:

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
exit
```

Connect again (step 3) so the group change applies, then:

```bash
docker --version && docker compose version
git clone https://github.com/shlok38/Cloud-Pulse.git
cd Cloud-Pulse
```

## 5. Create the production settings

```bash
bash deploy/make-prod-env.sh <DOMAIN> <your-gmail-address>
```

It creates `.env` with HTTPS settings, new random secrets, and an admin account for your
email, and prints the **admin password**. Write it down.

Then add the two secrets that only you have:

```bash
nano .env
```

- `SMTP_PASSWORD=` your 16-character Gmail App Password (without spaces). Best: create a
  **new** App Password for the server.
- `GOOGLE_CLIENT_ID=` and `GOOGLE_CLIENT_SECRET=` the same values as on your laptop
  (optional; leave empty to hide the Google button).

Save with **Ctrl+O, Enter**, exit with **Ctrl+X**.

## 6. Start it

```bash
docker compose up -d --build
```

The first build takes 5–10 minutes. Check:

```bash
docker compose ps                 # everything "Up", backend/kafka/postgres "healthy"
docker compose logs caddy | tail  # look for "certificate obtained successfully"
```

Open **https://&lt;DOMAIN&gt;**. You should see the CloudPulse landing page with a padlock.
Sign in with your email and the admin password from step 5.

## 7. Google sign-in on the new address

In https://console.cloud.google.com → your CloudPulse project → **APIs & Services →
Credentials** → your OAuth client → **Authorized redirect URIs → Add URI**:

```
https://<DOMAIN>/api/auth/google/callback
```

Save. Keep the localhost URI too if you still use the laptop version. For anyone (not only
test users) to sign in, the consent screen must be **In production** (Audience → Publish app).

## 8. Check it works

- Dashboard shows `docker-host`: these are now the **Azure VM's own** CPU, memory, disk and
  network.
- **Settings → Send test email** arrives in your inbox.
- **Websites → Add** a public site; it shows Up within 30 seconds.
- From your laptop, these must **fail** (they are private):
  `curl -m 5 http://<DOMAIN>:5433`, `curl -m 5 http://<DOMAIN>:9090`, `curl -m 5 http://<DOMAIN>:8025`.

## 9. Update after changing the code

Push from your laptop to GitHub, then on the VM:

```bash
cd ~/Cloud-Pulse && git pull && docker compose up -d --build
```

## 10. Save credit, and clean up

- **Pause:** VM → **Stop**. Status must say *Stopped (deallocated)*; then the VM itself costs
  nothing (the disk and IP cost a few cents a day). **Start** it again later; the containers
  come back by themselves. The domain name stays the same.
- **Check spending:** Cost Management → Cost analysis.
- **Finished with the project:** Resource groups → `cloudpulse-rg` → **Delete resource group**.
  This removes the VM, disk, IP and all data.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| Browser shows a certificate error | `docker compose logs caddy`. Ports 80/443 must be open (VM → Networking) and `DOMAIN` in `.env` must exactly match the DNS name. Fix, then `docker compose up -d`. |
| `502 Bad Gateway` | The frontend or backend is still starting: `docker compose ps`, `docker compose logs backend`. |
| Sign-in works, then "Please sign in" again at once | The site must be opened with `https://`; `COOKIE_SECURE=true` cookies are not sent over http. |
| No emails | `docker compose logs notifier`. Usually a wrong or old App Password in `SMTP_PASSWORD`; change it and run `docker compose up -d`. |
| Google: `redirect_uri_mismatch` | The URI in Google Cloud must be exactly `https://<DOMAIN>/api/auth/google/callback`. |
| Things get slow or containers restart | Check memory with `free -h`. Use Standard_B2s or larger. |
| `.env already exists` from the script | You already created it. Edit it with `nano .env`, or `mv .env .env.old` to start over. |

## Honest limits of this deployment

- One VM, one Kafka broker and one database: if the VM is down, the site is down. No backups
  are configured. Copy the database with
  `docker compose exec postgres pg_dump -U cloudpulse cloudpulse > backup.sql` if it matters.
- Anyone can sign up (`ALLOW_SIGNUP=true`). To stop new sign-ups, set it to `false` in `.env` and run
  `docker compose up -d` (existing accounts and Google users who already have an account keep working).
- It is a student project with basic protections (HTTPS, hashed passwords, rate-limited
  sign-in, private internal ports), not a hardened production service.
