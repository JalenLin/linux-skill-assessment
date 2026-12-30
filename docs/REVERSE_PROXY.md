# 對外開放：反向代理與 HTTPS（選用）

> English: [en/REVERSE_PROXY.md](en/REVERSE_PROXY.md)

只在校內網路使用時**不需要**這份設定。需要 HTTPS、網域名稱，或作答者要從外網連線時才做。

不要直接把 lsa-web 的 port 80 轉到外網：登入密碼會以明碼傳送，後台登入頁也會一起露出。請由一台有 HTTPS 憑證的主機轉送：

1. **限制後台來源**：後台「系統設定」的「允許開啟後台的來源」只填內網網段
2. **設定反向代理**（以 nginx 為例）。網站只能放在根目錄，不能放在子路徑（例如 `/lsa/`）；同一個網域已經有別的網站時，
   改用另一個 port 或子網域

   ```nginx
   map $http_upgrade $lsa_connection { default upgrade; "" ""; }

   server {
       listen 443 ssl;                          # 或其他 port
       server_name lsa.example.com;
       ssl_certificate     /etc/letsencrypt/live/lsa.example.com/fullchain.pem;
       ssl_certificate_key /etc/letsencrypt/live/lsa.example.com/privkey.pem;

       location ~* ^/admin { return 404; }      # 後台只從內網直接連 lsa-web

       location / {
           proxy_pass http://<lsa-web IP>:80;
           proxy_http_version 1.1;
           proxy_set_header Host $http_host;
           proxy_set_header X-Forwarded-For $remote_addr;
           proxy_set_header X-Forwarded-Proto $scheme;
           proxy_set_header Upgrade $http_upgrade;        # 終端機（WebSocket）
           proxy_set_header Connection $lsa_connection;
           proxy_read_timeout 1h;
           proxy_send_timeout 1h;
       }
   }
   ```

3. **讓 lsa-web 信任這台代理**，才會記錄作答者真正的 IP（IP 比對、登入次數限制、後台來源限制都靠它）。在 lsa-web 的 `/etc/lsa/env`
   （部署不會覆蓋）加上下面這行，再 `systemctl restart lsa`：

   ```
   FORWARDED_ALLOW_IPS=127.0.0.1,<代理的 IP>
   ```
4. **確認防火牆**：代理主機要開放對外的 port，並連得到 lsa-web 的 port 80；lsa-web 的 IP 要固定
5. **從外網測試**：登入、開題、終端機正常；`/admin` 是 404；後台「IP 比對」看到的是自己的外網 IP，不是代理的 IP
