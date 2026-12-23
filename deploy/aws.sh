#!/usr/bin/env bash
# The server on AWS. Run it in CloudShell, the terminal in the AWS console:
#   ./deploy/aws.sh create | connect [command] | stop | start
set -euo pipefail
export AWS_PAGER=""

NAME=assistant
KEY=~/assistant-key.pem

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

case ${1:-} in
  create) create ;;
  connect) connect "${@:2}" ;;
  stop) id=$(server running) && aws ec2 stop-instances --instance-ids "$id" --output text ;;
  start) id=$(server stopped) && aws ec2 start-instances --instance-ids "$id" --output text ;;
  *) sed -n '2,3s/^# //p' "$0" && exit 1 ;;
esac
