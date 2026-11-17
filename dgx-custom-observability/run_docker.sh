#!/usr/bin/env bash
# run_docker.sh: Safe Docker launcher with automatic GPU/CDI failure detection and fallback

set -e

IMAGE_NAME="${IMAGE_NAME:-dgx-metrics-collector}"
IMAGE_TAG="${IMAGE_TAG:-latest}"
IMAGE="${IMAGE:-$IMAGE_NAME:$IMAGE_TAG}"
CONTAINER_NAME="${CONTAINER_NAME:-$IMAGE_NAME}"

is_cdi_or_gpu_error() {
    local msg="$1"
    if echo "$msg" | grep -Eiq "CDI|no known GPU vendor|could not select device driver|unknown device|nvidia-container-cli|driver not loaded|NVIDIA driver|unknown flag: --gpus|cuda driver"; then
        return 0
    fi
    return 1
}

ensure_image() {
    if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
        echo "==> Image '$IMAGE' not found locally. Building..."
        docker build -t "$IMAGE" -f metrics_collector/Dockerfile metrics_collector
    fi
}

probe_gpu_support() {
    ensure_image
    local probe_err
    set +e
    probe_err=$(docker run --rm --gpus all --entrypoint true "$IMAGE" 2>&1)
    local code=$?
    set -e

    if [ $code -eq 0 ]; then
        return 0
    fi

    echo "$probe_err"
    return 1
}

run_container() {
    local mode="${1:-daemon}"
    shift || true

    local it_flag="-it"
    if [ ! -t 0 ]; then
        it_flag=""
    fi

    local extra_args=()
    if [ "$mode" = "once" ]; then
        extra_args=(--entrypoint python3 "$IMAGE" -m src.main)
    else
        extra_args=("$IMAGE")
    fi

    echo "==> Probing Docker GPU / CDI capability..."
    local probe_output
    if probe_output=$(probe_gpu_support); then
        echo "==> Docker GPU / CDI verified. Running with GPU access (--gpus all)..."
        docker run --rm $it_flag \
            --name "$CONTAINER_NAME" \
            --gpus all \
            --pid host \
            -v /proc:/host/proc:ro \
            -v /sys:/host/sys:ro \
            -v textfile_metrics:/output \
            "$@" \
            "${extra_args[@]}"
    else
        if is_cdi_or_gpu_error "$probe_output"; then
            echo ""
            echo "================================================================================"
            echo "WARNING: Docker GPU initialization failed:"
            echo "  $probe_output"
            echo ""
            echo "==> Falling back: Running container with CPU and Memory metrics only."
            echo "================================================================================"
            echo ""
            docker run --rm $it_flag \
                --name "$CONTAINER_NAME" \
                --pid host \
                -v /proc:/host/proc:ro \
                -v /sys:/host/sys:ro \
                -v textfile_metrics:/output \
                "$@" \
                "${extra_args[@]}"
        else
            echo "==> Container preflight failed with non-GPU error:" >&2
            echo "$probe_output" >&2
            return 1
        fi
    fi
}

compose_up() {
    echo "==> Checking if Docker daemon supports GPU CDI reservations..."
    local probe_output
    if probe_output=$(probe_gpu_support); then
        echo "==> NVIDIA GPU / CDI verified. Starting compose stack with GPU support..."
        if [ -f "docker-compose.gpu.yaml" ]; then
            docker compose -f docker-compose.yaml -f docker-compose.gpu.yaml up -d --build
        else
            docker compose up -d --build
        fi
    else
        if is_cdi_or_gpu_error "$probe_output"; then
            echo ""
            echo "================================================================================"
            echo "WARNING: Docker GPU / CDI not available ($probe_output)."
            echo "==> Falling back to CPU and Memory metrics stack."
            echo "================================================================================"
            echo ""
        else
            echo "==> No GPU detected or initialization failed. Starting stack with CPU and Memory metrics only..."
        fi
        docker compose -f docker-compose.yaml up -d --build
    fi
}

case "${1:-run}" in
    run)
        run_container daemon
        ;;
    run-once)
        run_container once
        ;;
    compose-up)
        compose_up
        ;;
    *)
        echo "Usage: $0 {run|run-once|compose-up}"
        exit 1
        ;;
esac
