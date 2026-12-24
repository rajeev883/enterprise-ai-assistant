#!/usr/bin/env bash
# The server on AWS. Run it in CloudShell, the terminal in the AWS console:
#   ./deploy/aws.sh create | connect [command] | stop | start | bedrock-key
set -euo pipefail
export AWS_PAGER=""

NAME=assistant
KEY=~/assistant-key.pem
BEDROCK_USER=assistant-bedrock
BEDROCK_URL=${BEDROCK_BASE_URL:-https://bedrock-mantle.ap-south-1.api.aws/v1}

find_server() { # what to show, then the states to look in
  aws ec2 describe-instances --query "Reservations[].Instances[].$1" --output text \
    --filters "Name=tag:Name,Values=$NAME" "Name=instance-state-name,Values=$2"
}

server() { # the states to look in
  local id
  id=$(find_server InstanceId "$1")
  if [[ -z $id ]]; then
    echo "There is no server in the state: $1" >&2
    exit 1
  fi
  echo "$id"
}

create() {
  local image group port id address
  if [[ -n $(find_server InstanceId pending,running,stopping,stopped) ]]; then
    echo "The server already exists."
    return
  fi
  if [[ ! -f $KEY ]]; then
    aws ec2 create-key-pair --key-name assistant-key --query KeyMaterial --output text > "$KEY.new"
    chmod 400 "$KEY.new"
    mv "$KEY.new" "$KEY"
  fi
  image=$(aws ssm get-parameter --query Parameter.Value --output text --name \
    "${IMAGE_PARAMETER:-/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id}")
  group=$(aws ec2 describe-security-groups --filters "Name=group-name,Values=$NAME" \
    --query 'SecurityGroups[].GroupId' --output text)
  if [[ -z $group ]]; then
    group=$(aws ec2 create-security-group --group-name "$NAME" --description "SSH and web" \
      --query GroupId --output text)
    for port in 22 80 443; do
      aws ec2 authorize-security-group-ingress --group-id "$group" --protocol tcp \
        --port "$port" --cidr 0.0.0.0/0 > /dev/null
    done
  fi
  id=$(aws ec2 run-instances --image-id "$image" --instance-type m7i-flex.large \
    --key-name assistant-key --security-group-ids "$group" \
    --block-device-mappings 'DeviceName=/dev/sda1,Ebs={VolumeSize=30,VolumeType=gp3}' \
    --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
    --query 'Instances[0].InstanceId' --output text)
  aws ec2 wait instance-running --instance-ids "$id"
  # A fixed address. Without it, the address changes at each stop.
  address=$(aws ec2 allocate-address --query AllocationId --output text)
  aws ec2 associate-address --instance-id "$id" --allocation-id "$address" > /dev/null
  echo "The address of the server is: $(find_server PublicIpAddress running)"
}

connect() {
  server running > /dev/null
  ssh -t -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=30 -i "$KEY" \
    "ubuntu@$(find_server PublicIpAddress running)" "$@"
}

bedrock_answers() { # key
  curl -s --max-time 30 "$BEDROCK_URL/chat/completions" -H @<(echo "Authorization: Bearer $1") \
    -H "Content-Type: application/json" \
    -d '{"model": "openai.gpt-oss-20b", "max_completion_tokens": 200, "messages": [{"role": "user", "content": "Say OK"}]}'
}

delete_bedrock_keys() { # ids
  local id
  for id in "$@"; do
    aws iam delete-service-specific-credential --user-name "$BEDROCK_USER" \
      --service-specific-credential-id "$id"
  done
}

# Makes a key that can only ask models, and saves it in .env on the server. It is never shown.
bedrock_key() {
  local address old made id key reply
  address=$(find_server PublicIpAddress running)
  if [[ -z $address ]]; then
    echo "Start the server first: ./deploy/aws.sh start" >&2
    exit 1
  fi
  if ! aws iam get-user --user-name "$BEDROCK_USER" > /dev/null 2>&1; then
    aws iam create-user --user-name "$BEDROCK_USER" > /dev/null
  fi
  aws iam put-user-policy --user-name "$BEDROCK_USER" --policy-name ask-models --policy-document '{
    "Version": "2012-10-17",
    "Statement": [
      {"Effect": "Allow", "Action": "bedrock-mantle:CreateInference",
       "Resource": "arn:aws:bedrock-mantle:*:*:project/*"},
      {"Effect": "Allow", "Action": "bedrock-mantle:CallWithBearerToken", "Resource": "*"}
    ]
  }'
  old=$(aws iam list-service-specific-credentials --user-name "$BEDROCK_USER" \
    --query 'ServiceSpecificCredentials[].ServiceSpecificCredentialId' --output text)
  made=$(aws iam create-service-specific-credential --user-name "$BEDROCK_USER" \
    --service-name bedrock.amazonaws.com --credential-age-days 180 --output json)
  id=$(jq -r .ServiceSpecificCredential.ServiceSpecificCredentialId <<< "$made")
  key=$(jq -r '.ServiceSpecificCredential | .ServiceApiKeyValue // .ServiceCredentialSecret // empty' <<< "$made")

  echo "Waiting until AWS accepts the new key (up to 2 minutes)"
  for _ in {1..12}; do
    reply=$(bedrock_answers "$key" || true)
    if jq -e '.choices[0].message' <<< "$reply" > /dev/null 2>&1; then break; fi
    sleep 8
  done
  if ! jq -e '.choices[0].message' <<< "$reply" > /dev/null 2>&1; then
    delete_bedrock_keys "$id"
    echo "Stopped: Bedrock didn't answer. Nothing was changed on the server. It said:" >&2
    reply=${reply//"$key"/***}
    echo "${reply:0:400}" >&2
    exit 1
  fi
  # The key goes through the connection's input, so it isn't in any command line.
  if ! ssh -o StrictHostKeyChecking=accept-new -i "$KEY" "ubuntu@$address" \
    'cd enterprise-ai-assistant && sudo bash -c '\''
      set -e
      read -r key
      rest=$(grep -v "^BEDROCK_API_KEY=" .env)
      printf "%s\nBEDROCK_API_KEY=%s\n" "$rest" "$key" > .env
      docker compose up -d --wait gateway > /dev/null 2>&1 < /dev/null'\''' <<< "$key"; then
    delete_bedrock_keys "$id"
    echo "Stopped: the key couldn't be saved on the server. Run this again." >&2
    exit 1
  fi
  # shellcheck disable=SC2086  # one word for each id
  delete_bedrock_keys $old
  echo "DONE. The Bedrock key works and is saved on the server."
}

case ${1:-} in
  create) create ;;
  connect) connect "${@:2}" ;;
  stop) id=$(server running) && aws ec2 stop-instances --instance-ids "$id" --output text ;;
  start) id=$(server stopped) && aws ec2 start-instances --instance-ids "$id" --output text ;;
  bedrock-key) bedrock_key ;;
  *) sed -n '2,3s/^# //p' "$0" && exit 1 ;;
esac
