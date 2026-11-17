#!/usr/bin/env bash
# 构建并推送 ZebraRAG 服务镜像；可选跑一次容器冒烟。
#
# 为什么这个脚本在仓库里而不是只写在 CI 里：
# 本机的 GitLab runner 是 docker executor（Linux 容器），Windows Docker Desktop 下
# 既挂不了 /var/run/docker.sock（报 invalid volume specification），也没法 privileged dind
# （镜像拉不动）。所以「构建」这一步暂时只能在宿主上跑——脚本化保证它可重复，
# CI 里那条 build 作业留在 .gitlab-ci.yml 但只挂在带 docker 标签的 runner 上。
#
# 用法：
#   bash scripts/build-push-image.sh                # 构建 + 打 SHA/latest 两个 tag
#   bash scripts/build-push-image.sh --push        # 再推到本机 registry
#   bash scripts/build-push-image.sh --push --run  # 推完起一个容器验 /health，然后删掉
#
# 环境变量：REGISTRY（默认 127.0.0.1:5000）、IMAGE（默认 zebraops/zebra-rag）
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REGISTRY="${REGISTRY:-127.0.0.1:5000}"
IMAGE="${IMAGE:-zebraops/zebra-rag}"
SHA="$(cd "$ROOT" && git rev-parse --short HEAD)"
PUSH=0; RUN=0
for a in "$@"; do
  case "$a" in
    --push) PUSH=1 ;;
    --run)  RUN=1 ;;
    *) echo "未知参数：$a"; exit 2 ;;
  esac
done

LOCAL_TAG="zebra-rag:local"
echo "▶ 构建 $IMAGE:$SHA（$ROOT）"
# 必须在仓库目录里 build：MSYS 的 /f/code/... 路径 docker 解析不了（会报 open Dockerfile: no such file）
if ! ( cd "$ROOT" && docker build -t "$LOCAL_TAG" . ); then
  echo "❌ 构建失败"; exit 1
fi
docker tag "$LOCAL_TAG" "$REGISTRY/$IMAGE:$SHA"
docker tag "$LOCAL_TAG" "$REGISTRY/$IMAGE:latest"
SIZE=$(docker image inspect "$LOCAL_TAG" --format '{{.Size}}' | awk '{printf "%.0f MB", $1/1024/1024}')
echo "✅ 构建完成：$REGISTRY/$IMAGE:$SHA（$SIZE）"

if [ "$PUSH" -eq 1 ]; then
  echo "▶ 推送到 $REGISTRY"
  docker push "$REGISTRY/$IMAGE:$SHA" || { echo "❌ 推送失败"; exit 1; }
  docker push "$REGISTRY/$IMAGE:latest" || { echo "❌ 推送失败"; exit 1; }
  echo "✅ 已推送"
  # 回读 registry，确认 tag 真在里面（push 成功不等于 registry 记下了）
  TAGS=$(curl -s "http://$REGISTRY/v2/$IMAGE/tags/list" || true)
  echo "   registry 回读：${TAGS:-<无响应>}"
fi

if [ "$RUN" -eq 1 ]; then
  echo "▶ 容器冒烟（连宿主 PG 15432，验 /health）"
  ENVF="${ZEBRA_ENV_FILE:-F:/code/ZebraAgent/deploy/local/stack.env}"
  # stack.env 是 `export K=V` 形态，docker -e 不认 export 前缀，这里剥离后按需挑选
  pick() { grep -E "^export $1=" "$ENVF" 2>/dev/null | head -1 | sed -E "s/^export $1=//; s/^\"//; s/\"$//" ; }
  NAME="zebra-rag-smoke-$$"
  docker run -d --name "$NAME" -p 24124:4124 \
    -e PG_SERVER=host.docker.internal:15432 \
    -e PG_USER="$(pick PG_USER)" -e PG_PASSWORD="$(pick PG_PASSWORD)" -e PG_DB=zebra_rag \
    -e LLM_API_ENDPOINT="$(pick LLM_API_ENDPOINT)" -e LLM_MODEL="$(pick LLM_MODEL)" \
    -e OPENAI_API_BASE="$(pick OPENAI_API_BASE)" -e OPENAI_API_KEY="$(pick OPENAI_API_KEY)" \
    -e EMBEDDING_MODEL="$(pick EMBEDDING_MODEL)" -e EMBEDDING_DIM="$(pick EMBEDDING_DIM)" \
    -e ZEBRA_SETTINGS_URL=http://host.docker.internal:4125/internal/settings/effective \
    -e ZEBRA_INTERNAL_TOKEN="$(pick ZEBRA_INTERNAL_TOKEN)" \
    -e NO_PROXY=127.0.0.1,localhost,host.docker.internal \
    --add-host host.docker.internal:host-gateway \
    "$LOCAL_TAG" >/dev/null || { echo "❌ 容器启动失败"; exit 1; }

  ok=0
  for i in $(seq 1 20); do
    sleep 3
    code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:24124/health || true)
    [ "$code" = "200" ] && { ok=1; break; }
  done
  if [ "$ok" = "1" ]; then
    echo "✅ 容器 /health = 200"
    curl -s http://127.0.0.1:24124/health | head -c 300; echo
  else
    echo "❌ 容器没起来，最后 20 行日志："
    docker logs --tail 20 "$NAME" 2>&1
  fi
  docker rm -f "$NAME" >/dev/null 2>&1
  [ "$ok" = "1" ] || exit 1
fi
