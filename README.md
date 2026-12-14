# SMART NOC para Zabbix 6.0

Monitoramento de discos **SAS, SATA e NVMe** em Linux/Proxmox, inclusive SAS atrás
de MegaRAID quando o `smartctl` expõe o passthrough. Pacote 1.0.4, coletor 1.0.2.

A revisão 1.0.4 adiciona nomes legíveis nos itens e alertas: `/dev/sda`,
`megaraid,1 /dev/sdc` ou `sat+megaraid,4 /dev/sdc`, conforme a identificação local.
Os IDs, caminhos de consulta, UUIDs, expressões e filtros existentes são preservados.
Para aplicar em um host já instalado, atualize o coletor **antes** de importar o
YAML revisado. Veja [Atualização dos nomes](#atualização-dos-nomes).

A revisão 1.0.3 corrige a opção de coleta para `--json=o`. A forma anterior,
`-j=o`, não é aceita pelo smartctl 7.3: a descoberta podia funcionar enquanto
todas as consultas falhavam. Atualize o coletor nos hosts já instalados executando
novamente o instalador com este pacote. O template YAML permanece igual.
O status passa a mostrar `version: "1.0.1"` depois da nova coleta.

A revisão 1.0.2 corrige a consulta de versão no instalador: usa `smartctl -j -V`,
habilitando JSON antes da opção que encerra o comando. A versão anterior podia
falhar com `JSONDecodeError` antes de instalar os arquivos.

O coletor consulta os discos como root por um serviço systemd. O Zabbix Agent 2
lê os snapshots de `/run/zabbix-smart-noc/` com `vfs.file.contents`. Não exige
novo UserParameter ou sudoers para o agente. O coletor não inicia autotestes nem
modifica discos/controladoras.

O template **SMART NOC Linux SAS SATA NVMe** tem chaves próprias `smart.noc.*`,
UUIDv4 válidos para o Zabbix 6.0 e recuperação automática por expressão. Um bit
de erro ativo mantém seu alerta aberto; quando o bit normaliza, o alerta fecha.
Contadores históricos continuam em problema enquanto a condição permanecer.

## Baixar e instalar no Proxmox

Requisitos: Linux com systemd, Python 3.9+, smartmontools 7.3+ em
`/usr/sbin/smartctl`, Zabbix Agent/Agent 2 instalado e usuário/grupo `zabbix`.
Para baixar: `curl`, `tar` e `sha256sum`. O instalador verifica os requisitos,
mas não instala ou atualiza pacotes do sistema.

Execute **como root**, inicialmente em um host piloto:

```bash
(
  set -eu
  smart_dir="$(mktemp -d)"
  curl --proto '=https' --tlsv1.2 -fL --retry 3 \
    'https://github.com/GBalde409/smart-noc-zabbix/archive/refs/heads/main.tar.gz' \
    -o "$smart_dir/smart-noc.tar.gz"
  tar -xzf "$smart_dir/smart-noc.tar.gz" --strip-components=1 --no-same-owner -C "$smart_dir"
  cd "$smart_dir"
  sha256sum -c SHA256SUMS
  sh ./instalar_smart_noc.sh
)
```

O repositório é público: **não precisa de token**. Baixe o pacote completo;
`instalar_smart_noc.sh` depende de `smart_noc_collect.py` e dos dois arquivos
da pasta `systemd/`. Para padronizar um deploy, substitua o endereço acima por
`https://github.com/GBalde409/smart-noc-zabbix/archive/COMMIT_SHA.tar.gz`, usando
o SHA completo de uma revisão que você tenha validado. `main` acompanha mudanças.
Os checksums do pacote verificam sua consistência; não são uma assinatura externa.

## Importar e validar

1. No Zabbix 6.0, importe [smart_noc_zabbix60.yaml](smart_noc_zabbix60.yaml).
2. Vincule **SMART NOC Linux SAS SATA NVMe** ao host piloto.
3. Confira o inventário físico, seriais, saúde, Exit status, temperatura e os
   horários de atualização. Aguarde a descoberta de até 5 minutos.
4. Após validar, migre o monitoramento antigo conforme o [LEIA-ME.md](LEIA-ME.md),
   preservando o histórico desejado. Eventos do template antigo não são migrados.

No Proxmox:

```bash
systemctl list-timers smart-noc.timer --no-pager
journalctl -u smart-noc.service -n 40 --no-pager
runuser -u zabbix -- cat /run/zabbix-smart-noc/status.json
runuser -u zabbix -- cat /run/zabbix-smart-noc/discovery.json
```

O serviço é `oneshot`: `inactive (dead)` após execução bem-sucedida é normal.
O timer deve estar ativo. A instalação é feita em **cada host** monitorado;
a importação do template é feita no Zabbix. Não é necessário reiniciar o Agent 2.

## Atualização dos nomes

1. Execute o instalador deste pacote em cada host que receberá o template atualizado.
2. Confira `version: "1.0.2"` em `status.json` e a macro `{#DISPLAYNAME}` em
   `discovery.json`. Os nomes são recalculados em cada coleta; não é necessário
   apagar o registro nem esperar o scan de uma hora.
3. Importe o `smart_noc_zabbix60.yaml` atualizado no Zabbix 6.0, permitindo atualizar
   os elementos existentes. Mantenha "Excluir ausentes" desmarcado.
4. Execute **NOC descoberta de discos SMART** agora ou aguarde até cinco minutos,
   além da sincronização de configuração. Confira os nomes nos itens e triggers.

Os protótipos passam a usar `{#DISPLAYNAME}` somente nos nomes. As chaves continuam
usando `{#NOCID}` e os filtros/macros de inclusão/exclusão conservam `{#NAME}` no
formato anterior. As tags `diskname` também conservam o valor anterior.

Um alias WWN disponível é resolvido para o caminho Linux atual, como `/dev/sda`.
Quando o alias estiver indisponível, seu endereço persistente é conservado.
Para MegaRAID em `/dev/bus/N`, o coletor lê o sysfs e verifica os dispositivos
do host SCSI correspondente. Um único caminho permite o nome `megaraid,1 /dev/sdc`.
Com vários caminhos, mostra, por exemplo,
`megaraid,1 /dev/bus/0 (via /dev/sda, /dev/sdc)`; sem correspondência, conserva
`megaraid,1 /dev/bus/0`. Listas longas exibem até três acessos e a quantidade
restante, mantendo os nomes curtos. O caminho de consulta original não é alterado.

No RAID, `/dev/sdc` nesse nome é um acesso pela controladora. O disco físico é
identificado pelo índice `megaraid,N` e pelo serial; essa relação não afirma
em qual volume lógico o disco participa ou onde um filesystem está montado.

O Zabbix mantém o nome registrado nos problemas já abertos. Os nomes atualizados
aparecem nos itens/triggers após a descoberta e nos próximos eventos. Não encerre
um problema real somente para atualizar seu nome.

## Testes e limites

```bash
python3 -m unittest discover -s tests -v
sh -n instalar_smart_noc.sh
```

São 52 testes simulados, incluindo nomes legíveis, identidade preservada, sysfs
com um ou vários caminhos, atualização de registros existentes, argumentos do
smartctl, oito caminhos mistos e a consulta de versão do instalador. Os testes
do YAML requerem PyYAML; sem ele, essa classe
é ignorada. O coletor usa somente a biblioteca padrão do Python. A validação em
hardware real e a importação na instância Zabbix devem ser confirmadas no piloto.

O pacote não substitui o monitoramento do RAID/controladora. Um aviso de ioctl
legado no kernel exige analisar a combinação driver/smartmontools; isoladamente
não prova defeito no disco. Consulte o [LEIA-ME.md](LEIA-ME.md) para recuperação,
macros, migração, diagnóstico e reversão.
