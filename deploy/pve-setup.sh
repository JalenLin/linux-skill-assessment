#!/bin/bash
# 在 PVE 主機上以 root 執行（可重複執行）。
#   ./pve-setup.sh network   建立測驗內網（預設 vmbr10）、lsa-web 專線（預設 vmbr11）+ 防火牆 + hookscript
#   ./pve-setup.sh perms     建立 pool / API 使用者與 token（token 只會印出一次）
#   ./pve-setup.sh base      建立 LXC base 範本 (VMID 9000)
#   ./pve-setup.sh basevm    建立 VM (cloud-init) base 範本 (VMID 9001)，給需要 kernel 功能的題目
#   ./pve-setup.sh web       建立 lsa-web 容器 (VMID 100)
#   ./pve-setup.sh config    產生 lsa-web 設定檔（隨機管理密碼）並放進 lsa-web
#   ./pve-setup.sh all       以上全部，依序執行
#   ./pve-setup.sh move-bridge <舊> <新>   測驗內網改名（例如舊安裝的 vmbr1 → vmbr10），所有機器的設定一起改
set -euo pipefail
cd "$(dirname "$0")"

BASE_VMID=${BASE_VMID:-9000}
BASEVM_VMID=${BASEVM_VMID:-9001}
CLOUDIMG_URL=${CLOUDIMG_URL:-https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img}
WEB_VMID=${WEB_VMID:-100}
WEB_NET0=${WEB_NET0:-"ip=dhcp"}          # 例如 WEB_NET0="ip=192.168.1.20/24,gw=192.168.1.1"
WEB_BR=${WEB_BR:-vmbr0}                 # lsa-web 對外（作答者連線）的 bridge；作答者網路在另一張網卡時指定那張網卡的 bridge
UP_BR=${UP_BR:-vmbr0}                   # 建置範本時上網走的 bridge（NAT）
# vmbr0～vmbr9 留給實體網卡；測驗內網與專線用 vmbr10 起。舊安裝沿用原本的測驗內網（找有 lsa-net.sh 的 bridge）
LINK_BR=${LINK_BR:-vmbr11}              # PVE ↔ lsa-web 專線（沒有實體網卡），lsa-web 經由它呼叫 PVE API
LINK_HOST=172.30.0.1; LINK_WEB=172.30.0.2
STORAGE=${STORAGE:-local-lvm}
TZ_NAME=${TZ_NAME:-Asia/Taipei}         # 時區（作答者環境、lsa-web、成績時間）
POOL=lsa
# LXC 映像：預設用 PVE 下載清單上最新的 Ubuntu 24.04 standard（清單取不到時用固定版本）
TEMPLATE=${TEMPLATE:-$( (pveam update >/dev/null 2>&1; pveam available --section system 2>/dev/null) \
  | awk '/ubuntu-24\.04-standard/ {print $2}' | sort -V | tail -1 || true)}
TEMPLATE=${TEMPLATE:-ubuntu-24.04-standard_24.04-2_amd64.tar.zst}
KEYDIR=${KEYDIR:-/root/lsa}
# 以下路徑可覆寫（單元測試用）
IFACES=${IFACES:-/etc/network/interfaces}
PVE_ETC=${PVE_ETC:-/etc/pve}
SBIN=${SBIN:-/usr/local/sbin}
SNIPPETS=${SNIPPETS:-/var/lib/vz/snippets}
LSA_BR=${LSA_BR:-$(awk '/^iface /{b=$2} /post-up .*lsa-net\.sh/{print b; exit}' "$IFACES" 2>/dev/null)}
LSA_BR=${LSA_BR:-vmbr10}                # 測驗內網 10.10.0.0/16（作答者環境、lsa-web 的 eth1）
NODE=$(hostname)

log() { echo -e "\e[1;34m==> $*\e[0m"; }

network() {
  log "$LSA_BR 測驗內網"
  if ! grep -q "^auto $LSA_BR\$" "$IFACES"; then
    cp "$IFACES" "$IFACES.bak.$(date +%s)"
    cat >> "$IFACES" <<EOF

auto $LSA_BR
iface $LSA_BR inet static
	address 10.10.0.1/16
	bridge-ports none
	bridge-stp off
	bridge-fd 0
	bridge-vlan-aware yes
	bridge-vids 2-4094
	post-up $SBIN/lsa-net.sh $LSA_BR $UP_BR
#linux-skill-assessment internal network
EOF
  else
    if ! awk -v b="$LSA_BR" '$1=="auto"&&$2==b{f=1} f&&/bridge-vlan-aware/{v=1} f&&/^$/{f=0} END{exit !v}' "$IFACES"; then
      # 舊安裝：測驗內網改成 VLAN-aware（多節點題的題目網路用；沒有 tag 的現有網卡不受影響）
      cp "$IFACES" "$IFACES.bak.$(date +%s)"
      sed -i "/^iface $LSA_BR /,/^\$/ s/^\(\s*\)bridge-fd 0\$/\1bridge-fd 0\n\1bridge-vlan-aware yes\n\1bridge-vids 2-4094/" \
        "$IFACES"
    fi
    # 舊安裝的 post-up 沒有帶 bridge 名稱
    sed -i "s|^\(\s*post-up .*lsa-net\.sh\)\$|\1 $LSA_BR $UP_BR|" "$IFACES"
  fi

  log "$LINK_BR lsa-web 專線"
  if ! grep -q "^auto $LINK_BR\$" "$IFACES"; then
    cp "$IFACES" "$IFACES.bak.$(date +%s)"
    cat >> "$IFACES" <<EOF

auto $LINK_BR
iface $LINK_BR inet static
	address $LINK_HOST/30
	bridge-ports none
	bridge-stp off
	bridge-fd 0
#linux-skill-assessment link: lsa-web -> PVE API (no physical port)
EOF
  fi
  install -m 755 pve/lsa-net.sh $SBIN/lsa-net.sh
  ifreload -a
  $SBIN/lsa-net.sh "$LSA_BR" "$UP_BR"

  log "hookscript（bridge port isolation）"
  cur=$(pvesh get /storage/local --output-format json | python3 -c 'import json,sys; print(json.load(sys.stdin)["content"])')
  case ",$cur," in *,snippets,*) ;; *) pvesm set local --content "${cur},snippets" ;; esac
  mkdir -p "$SNIPPETS"
  install -m 755 pve/lsa-hook.sh "$SNIPPETS/lsa-hook.sh"
}

perms() {
  log "pool / 使用者 / token"
  pveum pool list | grep -qw $POOL || pveum pool add $POOL --comment "linux-skill-assessment instances"
  pveum role list | grep -qw LsaPool || pveum role add LsaPool --privs "Pool.Audit,Pool.Allocate"
  pveum user list | grep -qw lsa@pve || pveum user add lsa@pve --comment "linux-skill-assessment API"
  mkdir -p $KEYDIR && chmod 700 $KEYDIR
  if ! pveum user token list lsa@pve 2>/dev/null | grep -qw web; then
    pveum user token add lsa@pve web --privsep 1 --comment "lsa-web" --output-format json > $KEYDIR/token.json
    chmod 600 $KEYDIR/token.json
    echo "token 已存到 $KEYDIR/token.json（只會產生一次）"
  fi
  # privsep token 的權限 = 使用者權限 ∩ token 權限，所以兩者都要給
  pveum acl modify /pool/$POOL --roles PVEVMAdmin,LsaPool --users lsa@pve
  pveum acl modify /pool/$POOL --roles PVEVMAdmin,LsaPool --tokens 'lsa@pve!web'
  pveum acl modify /storage/$STORAGE --roles PVEDatastoreUser --users lsa@pve
  pveum acl modify /storage/$STORAGE --roles PVEDatastoreUser --tokens 'lsa@pve!web'
  pveum acl modify /sdn/zones/localnetwork --roles PVESDNUser --users lsa@pve
  pveum acl modify /sdn/zones/localnetwork --roles PVESDNUser --tokens 'lsa@pve!web'
}

grader_key() {
  mkdir -p $KEYDIR && chmod 700 $KEYDIR
  [ -f $KEYDIR/grader_key ] || ssh-keygen -q -t ed25519 -N '' -C lsa-grader -f $KEYDIR/grader_key
}

base() {
  grader_key
  log "LXC 範本映像 $TEMPLATE"
  [ -f /var/lib/vz/template/cache/$TEMPLATE ] || pveam download local $TEMPLATE
  if pct status $BASE_VMID >/dev/null 2>&1; then
    echo "VMID $BASE_VMID 已存在，略過（要重建請先 pct destroy $BASE_VMID）"; return
  fi
  log "建立 base 容器 $BASE_VMID"
  pct create $BASE_VMID local:vztmpl/$TEMPLATE \
    --hostname lsa-base --unprivileged 1 --features nesting=1,keyctl=1 \
    --cores 1 --memory 512 --swap 256 --rootfs $STORAGE:8 \
    --net0 name=eth0,bridge=$LSA_BR,ip=10.10.255.250/16,gw=10.10.0.1,firewall=0 \
    --nameserver 1.1.1.1 --timezone $TZ_NAME --ostype ubuntu \
    --hookscript local:snippets/lsa-hook.sh --pool $POOL --tags lsa-base
  pct start $BASE_VMID
  for _ in $(seq 30); do pct exec $BASE_VMID -- getent hosts archive.ubuntu.com >/dev/null 2>&1 && break; sleep 1; done
  pct push $BASE_VMID $KEYDIR/grader_key.pub /tmp/grader_key.pub
  pct exec $BASE_VMID -- bash -euxc '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get -y full-upgrade
    apt-get install -y --no-install-recommends openssh-server python3 python3-apt sudo vim nano curl wget \
      less man-db iproute2 iputils-ping net-tools dnsutils cron rsyslog bash-completion lsof psmisc procps \
      tree file locales ca-certificates gnupg
    locale-gen en_US.UTF-8 && update-locale LANG=en_US.UTF-8
    # 測驗時沒有網路：關掉自動更新避免卡住
    systemctl disable --now unattended-upgrades apt-daily.timer apt-daily-upgrade.timer 2>/dev/null || true
    apt-get purge -y unattended-upgrades || true
    # 環境內的帳號 user / user，可 sudo
    id user >/dev/null 2>&1 || useradd -m -s /bin/bash user
    echo user:user | chpasswd
    usermod -aG sudo user
    echo "user ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/90-lsa-user && chmod 440 /etc/sudoers.d/90-lsa-user
    for h in /root /home/user; do
      install -d -m 700 $h/.ssh
      cat /tmp/grader_key.pub > $h/.ssh/authorized_keys
      chmod 600 $h/.ssh/authorized_keys
    done
    chown -R user:user /home/user/.ssh
    rm /tmp/grader_key.pub
    passwd -l root
    sed -i "s/^#\?PermitRootLogin.*/PermitRootLogin prohibit-password/" /etc/ssh/sshd_config
    systemctl enable ssh
    apt-get clean
    rm -rf /var/lib/apt/lists/*
  '
  pct shutdown $BASE_VMID
  pct set $BASE_VMID --net0 name=eth0,bridge=$LSA_BR,ip=10.10.255.250/16,firewall=0
  pct template $BASE_VMID
  log "base 範本完成"
}

basevm() {
  grader_key
  if qm status $BASEVM_VMID >/dev/null 2>&1; then
    echo "VMID $BASEVM_VMID 已存在，略過（要重建請先 qm destroy $BASEVM_VMID）"; return
  fi
  img=/var/lib/vz/template/cache/$(basename $CLOUDIMG_URL)
  [ -f $img ] || { log "下載 cloud image"; wget -q -O $img.part $CLOUDIMG_URL && mv $img.part $img; }
  ip=10.10.255.251
  log "建立 base VM $BASEVM_VMID"
  qm create $BASEVM_VMID --name lsa-base-vm --memory 1024 --cores 1 --cpu host --ostype l26 \
    --net0 virtio,bridge=$LSA_BR,firewall=0 --scsihw virtio-scsi-single \
    --scsi0 $STORAGE:0,import-from=$img,discard=on --ide2 $STORAGE:cloudinit --boot order=scsi0 \
    --serial0 socket --vga serial0 \
    --ipconfig0 ip=$ip/16,gw=10.10.0.1 --nameserver 1.1.1.1 \
    --ciuser user --cipassword user --sshkeys $KEYDIR/grader_key.pub --ciupgrade 0 \
    --hookscript local:snippets/lsa-hook.sh --pool $POOL --tags lsa-base
  qm disk resize $BASEVM_VMID scsi0 8G
  qm start $BASEVM_VMID
  SSH="ssh -i $KEYDIR/grader_key -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 user@$ip"
  for _ in $(seq 90); do $SSH true 2>/dev/null && break; sleep 2; done
  $SSH 'cloud-init status --wait >/dev/null 2>&1; sudo bash -euxc "
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends python3 python3-apt sudo vim nano curl wget less man-db \
      iproute2 iputils-ping net-tools dnsutils cron rsyslog bash-completion lsof psmisc tree file locales
    locale-gen en_US.UTF-8 && update-locale LANG=en_US.UTF-8
    timedatectl set-timezone '"$TZ_NAME"'
    systemctl disable --now unattended-upgrades apt-daily.timer apt-daily-upgrade.timer 2>/dev/null || true
    apt-get purge -y unattended-upgrades snapd || true
    echo \"user ALL=(ALL) NOPASSWD:ALL\" > /etc/sudoers.d/90-lsa-user && chmod 440 /etc/sudoers.d/90-lsa-user
    install -d -m 700 /root/.ssh && cp /home/user/.ssh/authorized_keys /root/.ssh/authorized_keys
    sed -i \"s/^#\\?PermitRootLogin.*/PermitRootLogin prohibit-password/\" /etc/ssh/sshd_config
    rm -f /etc/ssh/sshd_config.d/*cloudimg*
    printf \"disable_root: false\\nssh_deletekeys: true\\n\" > /etc/cloud/cloud.cfg.d/99-lsa.cfg
    apt-get clean
    cloud-init clean --logs
    truncate -s 0 /etc/machine-id
  "'
  qm shutdown $BASEVM_VMID --timeout 120
  qm set $BASEVM_VMID --ipconfig0 ip=$ip/16
  qm template $BASEVM_VMID
  log "base VM 範本完成"
}

# lsa-web 裡的服務以 lsa 身分執行：機密檔給 lsa 群組可讀（第一次安裝時還沒有 lsa，由 install.sh 設定）
web_perms() {
  pct exec $WEB_VMID -- sh -c 'getent group lsa >/dev/null && chgrp lsa /etc/lsa/grader_key /etc/lsa/config.yaml 2>/dev/null; true'
}

web() {
  grader_key
  [ -f /var/lib/vz/template/cache/$TEMPLATE ] || pveam download local $TEMPLATE
  if ! pct status $WEB_VMID >/dev/null 2>&1; then
    log "建立 lsa-web 容器 $WEB_VMID"
    pct create $WEB_VMID local:vztmpl/$TEMPLATE \
      --hostname lsa-web --unprivileged 1 --features nesting=1 \
      --cores 4 --memory 4096 --swap 1024 --rootfs $STORAGE:20 \
      --net0 name=eth0,bridge=$WEB_BR,$WEB_NET0 \
      --net1 name=eth1,bridge=$LSA_BR,ip=10.10.0.2/16 \
      --net2 name=eth2,bridge=$LINK_BR,ip=$LINK_WEB/30 \
      --timezone $TZ_NAME --ostype ubuntu --onboot 1 --tags lsa-web
    pct start $WEB_VMID
    sleep 5
  fi
  if ! pct config $WEB_VMID | grep -q "^net2:"; then   # 舊安裝：補上專線
    log "lsa-web 加上專線 eth2（$LINK_WEB）"
    pct set $WEB_VMID --net2 name=eth2,bridge=$LINK_BR,ip=$LINK_WEB/30
  fi
  pct exec $WEB_VMID -- mkdir -p /etc/lsa
  pct push $WEB_VMID $KEYDIR/grader_key /etc/lsa/grader_key --perms 640
  web_perms
  log "lsa-web IP："
  pct exec $WEB_VMID -- ip -br -4 addr
}

config() {
  [ -f $KEYDIR/token.json ] || { echo "找不到 $KEYDIR/token.json，請先執行 perms"; exit 1; }
  if [ ! -f $KEYDIR/config.yaml ]; then
    log "產生 $KEYDIR/config.yaml"
    local token pw sk
    token=$(python3 -c "import json; print(json.load(open('$KEYDIR/token.json'))['value'])")
    pw=$(python3 -c "import secrets, string; print(''.join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(12)))")
    sk=$(python3 -c "import secrets; print(secrets.token_urlsafe(36))")
    umask 077
    echo "$pw" > $KEYDIR/admin_password
    cat > $KEYDIR/config.yaml <<EOF
secret_key: "$sk"
admin_user: admin
admin_password: "$pw"
data_dir: /var/lib/lsa/data
questions_dir: /var/lib/lsa/questions
pve_host: $LINK_HOST
pve_node: $NODE
pve_user: lsa@pve
pve_token_name: web
pve_token_value: "$token"
pve_storage: $STORAGE
bridge: $LSA_BR
ssh_key: /etc/lsa/grader_key
timezone: $TZ_NAME
EOF
  else
    echo "$KEYDIR/config.yaml 已存在，沿用（要重新產生請先刪除）"
  fi
  pct exec $WEB_VMID -- mkdir -p /etc/lsa
  pct push $WEB_VMID $KEYDIR/config.yaml /etc/lsa/config.yaml --perms 640
  web_perms
  log "設定檔已放到 lsa-web:/etc/lsa/config.yaml；後台帳號 admin，密碼在 $KEYDIR/admin_password"
}

move_bridge() {
  local old=${1:?用法：move-bridge <舊> <新>} new=${2:?用法：move-bridge <舊> <新>}
  grep -q "^auto $old\$" "$IFACES" || { echo "找不到 $old"; exit 1; }
  grep -q "^auto $new\$" "$IFACES" && { echo "$new 已存在"; exit 1; }
  local files running=""
  files=$(grep -lE "bridge=$old(,|\$)" "$PVE_ETC"/lxc/*.conf "$PVE_ETC"/qemu-server/*.conf 2>/dev/null || true)
  for f in $files; do
    id=$(basename "$f" .conf)
    case $f in */lxc/*) st=$(pct status "$id") ;; *) st=$(qm status "$id") ;; esac
    [ "$st" = "status: running" ] && running="$running $id"
  done
  if [ -n "$running" ]; then
    echo "這些機器還在執行，請先關機（lsa-web 也要）：$running"; exit 1
  fi
  log "$old → $new：$(echo "$files" | grep -c . ) 台機器的設定"
  for f in $files; do sed -i -E "s/bridge=$old(,|\$)/bridge=$new\1/g" "$f"; done
  cp "$IFACES" "$IFACES.bak.$(date +%s)"
  sed -i -E "s/^(auto|iface) $old( |\$)/\1 $new\2/; s|^(\s*post-up .*lsa-net\.sh).*|\1 $new $UP_BR|" \
    "$IFACES"
  # 舊 bridge 不要自己刪：ifreload 會依設定檔拆掉（先刪掉的話 ifupdown2 會出錯）
  if [ -f $KEYDIR/config.yaml ]; then sed -i '/^bridge:/d' $KEYDIR/config.yaml; echo "bridge: $new" >> $KEYDIR/config.yaml; fi
  LSA_BR=$new network
  echo "完成。請執行 ./pve-setup.sh config 把設定檔放進 lsa-web，再啟動 lsa-web"
}

case "${1:-}" in
  network) network ;;
  perms) perms ;;
  base) base ;;
  basevm) basevm ;;
  web) web ;;
  config) config ;;
  all) network; perms; base; basevm; web; config ;;
  move-bridge) move_bridge "${2:-}" "${3:-}" ;;
  *) sed -n '2,10p' "$0"; exit 1 ;;
esac
