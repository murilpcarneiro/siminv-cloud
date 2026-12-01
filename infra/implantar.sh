#!/bin/bash
# Cria ou atualiza todos os recursos da solução na AWS (us-east-1).
# Pode ser executado de novo a qualquer momento: só muda o que mudou.
#
# Uso (no AWS CloudShell ou num terminal com a AWS CLI configurada
# com as credenciais do AWS Academy Learner Lab):
#     bash infra/implantar.sh
# Variáveis opcionais: IP_EQUIPE=200.1.2.3/32  TIPO_INSTANCIA=t3.small
set -euo pipefail

export AWS_DEFAULT_REGION=us-east-1
PILHA=siminv
RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
cd "$RAIZ"

echo "== $(date '+%d/%m/%Y %H:%M:%S') início da implantação"

CONTA=$(aws sts get-caller-identity --query Account --output text)
BUCKET="siminv-${CONTA}"

# ---------- 1. bucket S3 (código, cotações e resultados) ----------
if ! aws s3api head-bucket --bucket "$BUCKET" 2>/dev/null; then
  echo "== criando bucket $BUCKET"
  aws s3api create-bucket --bucket "$BUCKET" >/dev/null
fi
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
# resultados brutos dos lotes expiram em 7 dias (custo)
aws s3api put-bucket-lifecycle-configuration --bucket "$BUCKET" --lifecycle-configuration \
  '{"Rules":[{"ID":"expira-lotes","Status":"Enabled","Filter":{"Prefix":"lotes/"},"Expiration":{"Days":7}}]}'

# ---------- 2. cotações históricas da B3 ----------
if [ ! -f dados/cotacoes.csv ]; then
  echo "== baixando cotações da B3"
  python3 dados/preparar_cotacoes.py
fi
aws s3 cp dados/cotacoes.csv "s3://${BUCKET}/dados/cotacoes.csv" --only-show-errors

# ---------- 3. código dos serviços ----------
VERSAO=$(find entrada trabalhador -type f -not -path '*__pycache__*' -print0 | sort -z \
         | xargs -0 sha1sum | sha1sum | cut -c1-12)
CHAVE_CODIGO="codigo/codigo-${VERSAO}.zip"
TMP=$(mktemp -d)
python3 - "$TMP/codigo.zip" <<'EOF'
import os, sys, zipfile
with zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED) as z:
    for pasta in ("entrada", "trabalhador"):
        for raiz, dirs, arqs in os.walk(pasta):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for a in arqs:
                z.write(os.path.join(raiz, a))
EOF
aws s3 cp "$TMP/codigo.zip" "s3://${BUCKET}/${CHAVE_CODIGO}" --only-show-errors
rm -rf "$TMP"
echo "== código versão $VERSAO enviado"

# ---------- 4. segredos (gerados aqui, guardados no SSM, nunca no git) ----------
gerar_segredo() {
  if ! aws ssm get-parameter --name "$1" >/dev/null 2>&1; then
    echo "== gerando segredo $1"
    aws ssm put-parameter --name "$1" --type SecureString \
      --value "$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')" >/dev/null
  fi
}
gerar_segredo /siminv/banco/senha
gerar_segredo /siminv/token-interno

# ---------- 5. rede: VPC padrão, uma sub-rede em cada zona ----------
VPC=$(aws ec2 describe-vpcs --filters Name=isDefault,Values=true --query 'Vpcs[0].VpcId' --output text)
sub_da_zona() {
  aws ec2 describe-subnets --filters Name=vpc-id,Values="$VPC" Name=availability-zone,Values="$1" \
    Name=default-for-az,Values=true --query 'Subnets[0].SubnetId' --output text
}
SUB_A=$(sub_da_zona us-east-1a)
SUB_B=$(sub_da_zona us-east-1b)
IP_EQUIPE=${IP_EQUIPE:-"$(curl -s https://checkip.amazonaws.com)/32"}
echo "== VPC $VPC, sub-redes $SUB_A (us-east-1a) e $SUB_B (us-east-1b), SSH liberado para $IP_EQUIPE"

# ---------- 6. religa o banco se a sessão anterior o deixou parado ----------
for DB in siminv-primario siminv-replica; do
  ESTADO=$(aws rds describe-db-instances --db-instance-identifier "$DB" \
           --query 'DBInstances[0].DBInstanceStatus' --output text 2>/dev/null || echo inexistente)
  if [ "$ESTADO" = "stopped" ]; then
    echo "== religando $DB"
    aws rds start-db-instance --db-instance-identifier "$DB" >/dev/null || true
  fi
done

# ---------- 7. pilha CloudFormation ----------
echo "== $(date '+%H:%M:%S') criando/atualizando a pilha $PILHA (a primeira vez leva ~20 min por causa do RDS)"
aws cloudformation deploy \
  --stack-name "$PILHA" \
  --template-file infra/template.yaml \
  --no-fail-on-empty-changeset \
  --parameter-overrides \
    VpcId="$VPC" SubredeA="$SUB_A" SubredeB="$SUB_B" \
    ZonaA=us-east-1a ZonaB=us-east-1b \
    IpEquipe="$IP_EQUIPE" Bucket="$BUCKET" ChaveCodigo="$CHAVE_CODIGO" \
    TipoInstancia="${TIPO_INSTANCIA:-t3.micro}"

echo "== $(date '+%d/%m/%Y %H:%M:%S') implantação concluída"
aws cloudformation describe-stacks --stack-name "$PILHA" \
  --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' --output table
echo
echo "Instâncias:"
aws ec2 describe-instances \
  --filters Name=tag:Name,Values=siminv-entrada,siminv-trabalho Name=instance-state-name,Values=pending,running \
  --query 'Reservations[].Instances[].[Tags[?Key==`Name`]|[0].Value,InstanceId,Placement.AvailabilityZone,State.Name,LaunchTime]' \
  --output table
