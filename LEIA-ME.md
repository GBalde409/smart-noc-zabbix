# SMART NOC para Zabbix 6.0 — Linux/Proxmox

Revisão do pacote 1.0.4, preparada em 14/12/2026. Template: **SMART NOC Linux SAS SATA NVMe**.
A revisão 1.0.1 corrigiu os UUIDs do YAML para UUIDv4, exigidos pelo Zabbix 6.0.
A revisão 1.0.2 corrige a ordem das opções na consulta de versão do instalador:
`smartctl -j -V`. A opção `-V` encerra o processamento; JSON precisa ser habilitado
antes dela. Saídas inválidas agora geram mensagem clara, sem traceback Python.
Se a tentativa anterior parou com `JSONDecodeError` nessa etapa, execute novamente
a instalação usando o pacote atualizado. A falha ocorreu antes de instalar arquivos
ou iniciar o serviço.
A revisão 1.0.3 corrige a opção das consultas para `--json=o`; `-j=o` era inválida
e podia resultar em descoberta válida com todas as consultas em falha. Execute
novamente o instalador para atualizar os hosts já instalados. Essa revisão usava
o coletor 1.0.1 e não alterava o YAML.
A revisão 1.0.4 usa o coletor 1.0.2 e atualiza os nomes dos protótipos no YAML para
`{#DISPLAYNAME}`. Atualize primeiro o coletor e depois importe o YAML desta revisão.
O registro, os IDs, as chaves, os UUIDs, as expressões e os filtros são preservados.
Veja a seção [Atualização dos nomes no README](README.md#atualização-dos-nomes).
`UUIDS.json` registra os IDs aleatórios v4 para preservar a identidade em futuras revisões.

Este pacote inclui o template, um coletor Python, serviço/timer systemd e testes.
O YAML **requer instalar o coletor em cada host monitorado**. O agente consulta
arquivos usando `vfs.file.contents`; não precisa executar o coletor como root,
receber novo sudoers, UserParameter ou system.run.

O template tem nome, UUIDs e chaves próprios. Pode coexistir temporariamente com
`SMART by Zabbix agent 2` para validar um host piloto. Sua importação não modifica
o template original nem resolve os eventos antigos gerados por ele.

## Compatibilidade e funcionamento

- Destino: Linux/Proxmox com systemd, Agent/Agent 2 compatível com Zabbix 6.0.
- A leitura de arquivos permite usar o Agent 2 6.0.14; a atualização do
  agente continua recomendada separadamente.
- Python **3.9+**, `/usr/bin/python3`; smartmontools **7.3+**, `/usr/sbin/smartctl`.
- Não é um pacote para Windows/pfSense.
- A interface do agente deve estar configurada para os itens passivos do host.
  Regras existentes de AllowKey/DenyKey precisam permitir os três caminhos VFS
  do pacote: status.json, discovery.json e os arquivos de disco em `/run/zabbix-smart-noc/`.

O timer executa o coletor cerca de um minuto após terminar a execução anterior.
O coletor faz `smartctl --scan-open -j` inicialmente e a cada hora, e consulta os
caminhos conhecidos com `smartctl -a --json=o -d TIPO CAMINHO`. São dois processos
em paralelo, com timeout de 15 segundos por consulta. O serviço é somente leitura
em relação a discos/controladoras: não inicia testes, habilita SMART, altera
firmware, limpa logs ou modifica o armazenamento.

O coletor escreve snapshots compactos em RAM (`/run/zabbix-smart-noc`). Cada arquivo
tem um orçamento conservador de 60.000 bytes definido pelo pacote, para manter
as leituras pequenas; esse orçamento não é o limite máximo universal do item VFS.
Arquivos são substituídos atomicamente, com acesso root: zabbix e modo 0640.
O registro persistente fica em `/var/lib/smart-noc`, acessível somente ao root.
Um inventário acima desse limite gera falha explícita; não é truncado.

## Instalação no primeiro host

1. Guarde o export do template atual. Baixe e extraia o pacote completo conforme
   o [README.md](README.md). O instalador requer o coletor e as duas unidades
   systemd no mesmo pacote; baixar somente o arquivo `.sh` não é suficiente.
2. Entre no diretório extraído e execute:

   ```bash
   sudo sh instalar_smart_noc.sh
   ```

   O instalador verifica pré-requisitos, instala os arquivos, executa a primeira
   coleta, testa a leitura como usuário `zabbix` e habilita o timer. Não instala
   ou atualiza pacotes de sistema. Se a primeira descoberta falhar, o timer não é
   habilitado; o motivo aparece na saída e no journal do serviço.

3. Confira:

   ```bash
   systemctl status smart-noc.service smart-noc.timer --no-pager
   systemctl list-timers smart-noc.timer --no-pager
   journalctl -u smart-noc.service -n 40 --no-pager
   sudo -u zabbix cat /run/zabbix-smart-noc/status.json
   sudo -u zabbix cat /run/zabbix-smart-noc/discovery.json
   ```

   O serviço é `oneshot`: estar `inactive (dead)` depois de executar com sucesso
   é normal. Verifique o resultado da última execução e o timer ativo.

4. Compare o inventário com a controladora. **Caminhos não equivalem necessariamente
   a discos físicos**: um mesmo equipamento pode expor volume lógico e caminhos
   físicos. O coletor não junta cegamente dispositivos com seriais vazios ou iguais.
   Confira tipo, serial e modelo; só exclua um caminho lógico/duplicado depois de
   identificar a correspondência real. Filtros estão nas macros de nome do template.

5. No Zabbix: **Configuração → Templates → Importar**, selecione
   `smart_noc_zabbix60.yaml`. Como é um template novo, importe sua criação e a do
   grupo se necessário. Não é necessário usar "Excluir ausentes" no template antigo.

6. Vincule **SMART NOC Linux SAS SATA NVMe** ao host piloto. Aguarde a atualização
   da configuração, a coleta de arquivos a cada minuto e a descoberta (5 minutos).
   Se estiver disponível, execute a regra de descoberta agora.

7. Em **Monitoramento → Dados recentes**, filtre pelo host e nome **NOC**. Confira:

   | Indicador | Exemplo esperado em um SAS com teste concluído sem erros |
   |---|---|
   | Coleta válida | 1 |
   | Cobertura das métricas conhecidas | 1 |
   | Modelo | HGST HUC101860CSS200 |
   | Número de série | Conferir com o disco físico/controladora |
   | Exit status | 0 |
   | Saúde geral SMART | 1 |
   | Último autoteste: resultado | true |
   | Último autoteste: estado | 0 |
   | Defeitos adquiridos SAS | 0 |
   | Erros SAS não corrigidos | 0 nos três contadores |
   | Limiar térmico do disco | 50 °C, se continuar informado pelo firmware |

   Temperatura e horas mudam com o uso. Horas desde o último teste longo não são
   dias de calendário. `failed_segment=96` isolado não é usado como falha:
   o resultado é determinado pelo campo `result` do autoteste.

## Recuperação automática

Todas as triggers entregues usam recuperação **Expression**, modo **Single**,
sem fechamento manual e sem correlação por tag. No export 6.0,
`correlation_mode: DISABLED` significa que a correlação por tags está desabilitada;
no frontend corresponde ao fechamento de todos os problemas da trigger.

Os oito bits de Exit status são condições persistentes. Para o bit 4, a sequência
`0 → 4 → 4 → 0` abre, mantém, mantém e fecha. Um erro combinado, como 12,
continua contendo o bit 4. Cada bit tem seu alerta próprio.

Saúde geral e autoteste são separados. Autoteste abortado/interrompido gera
informação, não uma falsa falha de leitura. Um novo resultado concluído com
sucesso normaliza o alerta específico do último autoteste.

**Contadores cumulativos não se normalizam só por parar de crescer.** Defeitos
adquiridos, erros não corrigidos, CRC, mídia NVMe e bits históricos podem permanecer
positivos. Os alertas correspondentes ficam abertos enquanto a condição continuar
presente; podem normalizar após troca do disco ou um resultado corrigido pelo
próprio dispositivo. Não se apagam logs nem se forja zero para obter recuperação.
O pacote não faz fechamento por "silêncio" ou por mero reconhecimento.

Dados ausentes são descartados no pré-processamento, preservando o último valor
conhecido. Falha de consulta não gera saúde OK/Exit status 0. Alertas separados
indicam erro de coleta, ausência de métricas antes disponíveis e dados antigos.
O epoch gravado pelo coletor detecta cache congelado mesmo quando o agente lê
novamente o mesmo arquivo. Diferença de relógio/NTP também pode disparar esse alerta.

## Parâmetros operacionais

| Macro | Padrão | Tratativa |
|---|---|---|
| `{$SMART.TEMPERATURE.MAX.WARN}` | 50 | Ajustar ao hardware; no HGST com trip 50°C, considerar aviso operacional 45°C após validar ventilação/carga. |
| `{$SMART.TEMPERATURE.MAX.CRIT}` | 65 | Limite operacional; há também alerta independente ao atingir o trip informado pelo disco. |
| `{$SMART.NOC.MAXAGE}` | 5m | Idade máxima do snapshot; não usa somente o horário de recepção no Zabbix. |
| `{$SMART.NOC.NODATA}` | 10m | Ausência de recepção no Zabbix. |
| `{$SMART.HOURS.WARN}` | 43800 | Aviso informativo para planejamento, sem previsão de vida útil. |
| `{$SMART.ENDURANCE.WARN}` | 90 | Percentual consumido, conforme estimativa do fabricante. |
| `{$SMART.SELFTEST.AGE.ENABLED}` | 0 | Política opcional de antiguidade do teste longo, desabilitada por padrão. |
| `{$SMART.SELFTEST.AGE.HOURS}` | 2160 | 90 dias ligado, se essa política for habilitada. |
| `{$SMART.DISK.NAME.MATCHES}` | `^.*$` | Inclusão por nome do caminho descoberto. |
| `{$SMART.DISK.NAME.NOT_MATCHES}` | `^$` | Exclusão por nome; ajustar somente após conferir o inventário físico. |

Temperatura é armazenada a cada minuto para a média de 5 minutos. Os dados de
estado/frescura também são atualizados sem descarte. Identificação e contadores
menos frequentes usam heartbeat. JSONs mestres têm histórico 0; numéricos mantêm
7 dias de histórico e 60 de tendências onde aplicável. Contadores e estados não
devem ser confundidos com medições em tempo real ou interpretações universais
de RAW de SSDs. Raw_Read_Error_Rate/Seek_Error_Rate são diagnósticos do fabricante.

O escopo SAS inclui saúde, temperatura/trip, modelo/serial/firmware, defeitos
adquiridos, erros corrigidos/não corrigidos de leitura/escrita/verificação,
non-medium (JSON ou texto original quando disponível), endurance SAS SSD quando
exposta e autotestes. Estatísticas PHY e verificações de RAID/controladora devem
ser complementadas por monitoramento específico; este pacote não as substitui.

## Descoberta, troca e remoção de equipamentos

Para discos nativos, o coletor prefere um alias persistente `/dev/disk/by-id`
quando disponível. O acesso MegaRAID e outros tipos indexados conserva o caminho
e o tipo de passthrough. O ID representa esse endereço, não substitui a conferência
do serial/WWN. O nome visível resolve o alias para `/dev/sdX` quando possível, mas
a consulta e o ID continuam usando o endereço persistente. Para MegaRAID, o nome
inclui o tipo de acesso e o caminho identificado no sysfs, sem atribuir um disco
físico a um volume lógico quando houver vários caminhos na controladora.
Renumeração de controladora ou ausência de alias persistente exige
conferir o inventário após reboot/manutenção.

O inventário conserva caminhos conhecidos quando um scan falha ou fica vazio,
para evitar que um disco com defeito simplesmente desapareça do monitoramento.
Esses caminhos continuam sendo consultados e geram falha/atraso se indisponíveis.
Mudança do serial estabelece novas capacidades no coletor. Os itens usam um ID
derivado de caminho + tipo de acesso. O serial permite conferir a identidade real.

Na retirada intencional de um caminho antigo, revise o registro
`/var/lib/smart-noc/registry.json` em manutenção, com o timer parado, preservando
uma cópia. Exclua somente a entrada confirmada, reinicie a coleta e confira a
descoberta. Entradas novamente retornadas pelo scan serão recriadas. O Zabbix
mantém recursos perdidos por um dia; substituições de protocolo/atributos podem
deixar recursos antigos nesse período. Não há exclusão automática de disco só
porque falhou a consulta.

## Migração após validar o piloto

1. Observe o novo template e compare inventário, seriais, contadores e horários.
   Haverá duas fontes de monitoramento durante essa validação.
2. Para preservar o histórico antigo, use **Desvincular**, sem "Limpar", no template
   original. Em seguida desabilite, no host, a antiga regra `smart.disk.discovery`,
   os itens antigos com chaves `smart.disk.*` e as triggers antigas `SMART [...]`.
   Os novos itens são `smart.noc.*`/VFS e os nomes dos novos alertas começam por
   `NOC disco`, permitindo diferenciá-los.
3. Revise os eventos antigos: eles não são convertidos para eventos do novo template.
   Encerre os que já foram investigados e normalizados. Preserve a investigação
   dos problemas reais ainda presentes.
4. Repita nos demais hosts somente após validar o primeiro. O instalador pode ser
   distribuído pelo seu mecanismo de deploy SSH existente; não requer editar
   comandos por disco.

"Desvincular e limpar" remove itens/histórico do template antigo; não é o caminho
recomendado para preservar os dados. O histórico antigo não é mesclado com as
novas chaves.

## Diagnóstico e reversão

Se um arquivo existir mas o item falhar, conferir sua permissão, o usuário real
do agente e as regras AllowKey/DenyKey. Para conferir o item com o usuário do agente:

```bash
sudo -u zabbix zabbix_agent2 -c /etc/zabbix/zabbix_agent2.conf -t 'vfs.file.contents[/run/zabbix-smart-noc/status.json]'
```

Uma falha no scan/consulta fica no status e nos itens; falha do processo antes de
publicar status resulta em timestamp antigo. Use `journalctl -u smart-noc.service`.
Timeout no hardware muito lento exige avaliar primeiro a controladora; aumente
timeout/frescura somente com evidência. O serviço pode durar mais de um minuto;
não há sobreposição entre execuções, graças ao timer e ao bloqueio do registro.

Para reverter, reabilite/vincule o monitoramento anterior e valide sua coleta;
depois desabilite/desvincule o novo template e execute:

```bash
sudo systemctl disable --now smart-noc.timer
```

Preserve os arquivos e o registro até concluir a revisão. A desativação do timer
com o novo template ativo gera, corretamente, alerta de dados desatualizados.

## Validação entregue e limites

Os testes Python usam saídas simuladas e identificação sintética; não acessam
discos reais. A validação inclui
SAS/SATA/NVMe, resultados de autoteste, bits persistentes, JSON inválido,
preservação de inventário, ausência diferente de zero, arquivos atômicos e
referências do YAML. Também foi verificada a sintaxe shell e das unidades systemd.

```bash
python3 -m unittest discover -s tests -v
```

O coletor não requer PyYAML; somente os testes de estrutura do template usam esse
módulo e são ignorados se ele não estiver disponível. O YAML foi preparado com
os campos/enumerações do export 6.0. **A importação real na sua instância e a leitura
pela controladora precisam ser confirmadas no piloto**: não há acesso remoto ao
seu Zabbix nesta preparação. Nenhum teste longo é iniciado automaticamente.

O aviso de ioctl legado não é usado como prova de defeito. O pacote usa a descoberta
direta do smartctl, evitando a enumeração explícita de tipos legados feita pelo
plugin antigo, mas não promete eliminar todo aviso gerado por drivers/controladoras.
