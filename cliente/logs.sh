#!/bin/bash
# Mostra os logs das instâncias pelo AWS Systems Manager (SSM), sem SSH e sem
# chave .pem. Roda no CloudShell (ou onde a AWS CLI estiver configurada).
#
# Uso:
#   bash cliente/logs.sh                 # últimas 15 linhas de cada trabalhador
#   bash cliente/logs.sh trabalho 30     # últimas 30 linhas
#   bash cliente/logs.sh entrada         # instâncias do serviço de entrada
#   bash cliente/logs.sh trabalho 12 -f  # repete a cada 5 s (Ctrl+C para sair)
set -uo pipefail
export AWS_DEFAULT_REGION=us-east-1

SERVICO=${1:-trabalho}
LINHAS=${2:-15}
SEGUIR=${3:-}
case "$SERVICO" in
  trabalho) UNIDADE=siminv-trabalho ;;
  entrada)  UNIDADE=siminv-entrada ;;
  *) echo "uso: bash cliente/logs.sh [trabalho|entrada] [linhas] [-f]"; exit 1 ;;
esac

mostrar() {
  # instâncias em execução do serviço, com a zona
  mapfile -t INST < <(aws ec2 describe-instances \
    --filters "Name=tag:Name,Values=$UNIDADE" Name=instance-state-name,Values=running \
    --query 'Reservations[].Instances[].[InstanceId,Placement.AvailabilityZone]' --output text)
  if [ ${#INST[@]} -eq 0 ]; then
    echo "nenhuma instância $UNIDADE em execução"; return
  fi
  IDS=$(printf '%s\n' "${INST[@]}" | awk '{print $1}' | tr '\n' ' ')
  # -o cat: só a mensagem (o programa já põe horário, instância e zona)
  CMD="journalctl -u $UNIDADE --no-pager -o cat -n $LINHAS | grep -v -e PythonDeprecationWarning -e warnings.warn"
  CID=$(aws ssm send-command --instance-ids $IDS --document-name AWS-RunShellScript \
        --parameters "commands=[\"$CMD\"]" --query Command.CommandId --output text) || return
  for linha in "${INST[@]}"; do
    ID=${linha%%[[:space:]]*}; ZONA=${linha##*[[:space:]]}
    for _ in 1 2 3 4 5 6 7 8 9 10; do   # espera o comando terminar (até ~10 s)
      ST=$(aws ssm get-command-invocation --command-id "$CID" --instance-id "$ID" \
           --query Status --output text 2>/dev/null)
      [ "$ST" = "Success" ] || [ "$ST" = "Failed" ] && break
      sleep 1
    done
    echo "===== $ID ($ZONA) ====="
    aws ssm get-command-invocation --command-id "$CID" --instance-id "$ID" \
      --query StandardOutputContent --output text | cut -c1-160
  done
}

if [ "$SEGUIR" = "-f" ]; then
  while true; do clear; date '+%H:%M:%S'; mostrar; sleep 5; done
else
  mostrar
fi
