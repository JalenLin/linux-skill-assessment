> 中文版：[../REVERSE_PROXY.md](../REVERSE_PROXY.md)

# Exposing the website: reverse proxy and HTTPS (optional)

You **don't need** this if the website is only used on an internal network. Use it for HTTPS, a domain name, or participants connecting from the Internet.

Don't forward lsa-web's port 80 straight to the Internet: login passwords would travel unencrypted, and the admin login page would be exposed too. Use a host with an HTTPS certificate in front:

1. **Restrict the admin site**: in System settings, set "Sources allowed to open the admin site" to private networks only
2. **Set up the reverse proxy** (nginx shown). The website must be at the root, not under a path such as `/lsa/`; if the domain
   already serves another website, use another port or a subdomain

   ```nginx
   map $http_upgrade $lsa_connection { default upgrade; "" ""; }

   server {
       listen 443 ssl;                          # or another port
       server_name lsa.example.com;
       ssl_certificate     /etc/letsencrypt/live/lsa.example.com/fullchain.pem;
       ssl_certificate_key /etc/letsencrypt/live/lsa.example.com/privkey.pem;

       location ~* ^/admin { return 404; }      # open the admin site from the internal network, directly on lsa-web

       location / {
           proxy_pass http://<lsa-web IP>:80;
           proxy_http_version 1.1;
           proxy_set_header Host $http_host;
           proxy_set_header X-Forwarded-For $remote_addr;
           proxy_set_header X-Forwarded-Proto $scheme;
           proxy_set_header Upgrade $http_upgrade;        # terminals (WebSocket)
           proxy_set_header Connection $lsa_connection;
           proxy_read_timeout 1h;
           proxy_send_timeout 1h;
       }
   }
   ```

3. **Make lsa-web trust the proxy** so it records participants' real IPs (IP comparison, login limits and the admin source
   restriction rely on it). Add this line to `/etc/lsa/env` on lsa-web (deploys don't overwrite it), then `systemctl restart lsa`:

   ```
   FORWARDED_ALLOW_IPS=127.0.0.1,<proxy IP>
   ```
4. **Check firewalls**: the proxy host must allow the public port and be able to reach port 80 on lsa-web; lsa-web needs a fixed IP
5. **Test from the Internet**: login, opening a question and the terminal work; `/admin` is 404; the admin "IP comparison" page shows your public IP, not the proxy's
