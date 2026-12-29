#!/usr/bin/env bash
# Disposable two-node K3s-in-Docker lab. Requires trusted, privileged Docker.
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd)
cd "${CMOTION_SRC:?set CMOTION_SRC to the cMotion checkout}"
out=${1:?pass a new absolute output directory}
[[ $out == /* ]]
mkdir "$out"
work=$(mktemp -d)
id=cmotion-$(basename "$work" | tr '[:upper:].' '[:lower:]-')
export KUBECONFIG="$work/config"
k3s=rancher/k3s:v1.34.1-k3s1
cleanup() {
    for n in a b; do
        docker rm -fv "$id-$n" >/dev/null 2>&1 || true
    done
    docker network rm "$id" >/dev/null 2>&1 || true
    rm -rf "$work"
}
trap cleanup EXIT
case $(docker info --format '{{.Architecture}}') in
    x86_64|amd64) arch=amd64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) echo 'unsupported Docker architecture' >&2; exit 1 ;;
esac
go build -trimpath -o "$work/plugin" ./kubernetes/cmd/kubectl-cmotion
mkdir "$work/build"
GOOS=linux GOARCH="$arch" CGO_ENABLED=0 go build -trimpath -buildvcs=false \
    -o "$work/build/motion" ./kubernetes/cmd/cmotion-lab
docker build -t docker.io/library/cmotion-lab:v1 --output "type=docker,dest=$work/image.tar" \
    -f kubernetes/native/Dockerfile "$work/build"
docker network create "$id"
start_node() {
    local node=$1
    shift
    docker run -d --name "$id-$node" --hostname "worker-$node" --network "$id" \
        --privileged --tmpfs /run --tmpfs /var/run "$@"
}
start_node a -p 127.0.0.1::6443 "$k3s" server --node-name worker-a \
    --disable traefik,servicelb,metrics-server,local-storage --tls-san 127.0.0.1
for _ in {1..90}; do
    if docker exec "$id-a" cat /var/lib/rancher/k3s/server/node-token >"$work/token" 2>/dev/null; then break; fi
    sleep 1
done
test -s "$work/token"
port=$(docker port "$id-a" 6443/tcp | cut -d: -f2)
docker exec "$id-a" cat /etc/rancher/k3s/k3s.yaml | sed "s/:6443/:$port/" >"$KUBECONFIG"
start_node b -v "$work/token:/token:ro" "$k3s" agent --node-name worker-b \
    --server "https://$id-a:6443" --token-file /token
for _ in {1..90}; do
    if kubectl get node worker-b >/dev/null 2>&1; then break; fi
    sleep 1
done
kubectl wait node/worker-a node/worker-b --for=condition=Ready --timeout=90s
for n in a b; do
    docker exec -i "$id-$n" ctr -n k8s.io images import - <"$work/image.tar"
    docker exec "$id-$n" mkdir -p "/var/lib/cmotion-lab/worker-$n"
done
kubectl get nodes -o wide >"$out/nodes.txt"
kubectl create -f kubernetes/native/lab.yaml
lab() { kubectl -n cmotion-lab "$@"; }
flags=()
if [[ ${LOCAL_PVC:-0} == 1 ]]; then
    kubectl create -f kubernetes/native/local.yaml
    lab wait pvc --all --for=jsonpath='{.status.phase}'=Bound --timeout=60s
    flags+=(--include-volumes)
fi
lab wait pod/motion-gateway --for=condition=Ready --timeout=90s
lab wait endpointslice -l kubernetes.io/service-name=motion --for=jsonpath='{.endpoints[0].conditions.ready}'=true --timeout=60s
"$work/plugin" seed pod/ledger --to worker-a -n cmotion-lab --journal "$out/journal" \
    "${flags[@]}" >"$out/seed.json"
kubectl -n kube-system rollout status deployment/coredns --timeout=90s
kubectl create -f "$here/client.yaml"
lab wait pod/witness --for=condition=Ready --timeout=60s
python3 "$here/trial.py" --plugin "$work/plugin" --journal "$out/journal" \
    --moves "${MOVES:-4}" --interrupt --out "$out/results"
lab get pods -o json >"$out/pods.json"
