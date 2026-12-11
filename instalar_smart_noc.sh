#!/bin/sh
# Instala o coletor no host Linux/Proxmox. Não instala/atualiza pacotes do SO.
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if [ "$(id -u)" -ne 0 ]; then
    echo 'Execute como root: sudo sh instalar_smart_noc.sh' >&2
    exit 1
fi
for bin in /usr/bin/python3 /usr/sbin/smartctl; do
    if [ ! -x "$bin" ]; then
        echo "Pré-requisito ausente: $bin. Instale o pacote compatível com seu Proxmox/Debian." >&2
        exit 1
    fi
done
/usr/bin/python3 -c 'import sys; assert sys.version_info >= (3,9), "Requer Python 3.9 ou superior"'
/usr/bin/python3 -c 'import json,subprocess; v=json.loads(subprocess.check_output(["/usr/sbin/smartctl","-V","-j"]))["smartctl"]["version"]; assert tuple(v[:2]) >= (7,3), "Requer smartmontools 7.3 ou superior para a cobertura SAS proposta"'
getent group zabbix >/dev/null || { echo 'Grupo zabbix não encontrado; conferir instalação do agente.' >&2; exit 1; }
command -v systemctl >/dev/null || { echo 'Requer systemd.' >&2; exit 1; }
for dir in /run/zabbix-smart-noc /var/lib/smart-noc; do
    if [ -L "$dir" ]; then
        echo "Diretório não pode ser link simbólico: $dir" >&2
        exit 1
    fi
done
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0755 "$base/smart_noc_collect.py" /usr/local/libexec/smart_noc_collect.py
install -o root -g root -m 0644 "$base/systemd/smart-noc.service" /etc/systemd/system/smart-noc.service
install -o root -g root -m 0644 "$base/systemd/smart-noc.timer" /etc/systemd/system/smart-noc.timer
systemctl daemon-reload
systemctl start smart-noc.service
test -s /run/zabbix-smart-noc/status.json
test -s /run/zabbix-smart-noc/discovery.json
# Testa a leitura com a identidade do serviço, sem conceder sudo ao agente.
runuser -u zabbix -- /usr/bin/python3 -c 'import json; from pathlib import Path; p=Path("/run/zabbix-smart-noc"); s=json.loads((p/"status.json").read_text()); d=json.loads((p/"discovery.json").read_text()); [json.loads((p/(x["{#NOCID}"]+".json")).read_text()) for x in d]; print(json.dumps(s,ensure_ascii=False)); assert s["discovery_ok"] == 1 and s["devices_total"] > 0, "Descoberta incompleta: consultar journalctl -u smart-noc.service"'
systemctl enable --now smart-noc.timer
echo 'Coletor instalado. Importe smart_noc_zabbix60.yaml e vincule SMART NOC Linux SAS SATA NVMe ao host piloto.'
echo 'Valide os seriais e a quantidade física de discos antes de substituir o template anterior.'
