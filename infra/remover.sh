#!/bin/bash
# Remove todos os recursos criados por implantar.sh (fazer após a apresentação).
set -euo pipefail
export AWS_DEFAULT_REGION=us-east-1
PILHA=siminv
CONTA=$(aws sts get-caller-identity --query Account --output text)
BUCKET="siminv-${CONTA}"

echo "== $(date '+%H:%M:%S') removendo a pilha $PILHA (leva alguns minutos por causa do RDS)"
aws cloudformation delete-stack --stack-name "$PILHA"
aws cloudformation wait stack-delete-complete --stack-name "$PILHA"

echo "== esvaziando e removendo o bucket $BUCKET"
aws s3 rm "s3://${BUCKET}" --recursive --only-show-errors || true
aws s3api delete-bucket --bucket "$BUCKET" || true

echo "== removendo segredos do SSM"
aws ssm delete-parameters --names /siminv/banco/senha /siminv/token-interno >/dev/null || true

echo "== $(date '+%H:%M:%S') tudo removido"
