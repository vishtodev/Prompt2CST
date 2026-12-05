# Official upstream openEMS FDTD + CSXCAD Linux container for Prompt2CST
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    OPENEMS_INSTALL_PATH=/opt/openEMS \
    CSXCAD_INSTALL_PATH=/opt/openEMS \
    PATH="/opt/openEMS/venv/bin:/opt/openEMS/bin:${PATH}"

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /tmp
RUN git clone --depth 1 --branch v0.37.0 --recursive https://github.com/thliebig/openEMS-Project.git \
    && cd openEMS-Project \
    && ./scripts/install_deps.sh --auto --disable-gui --python \
    && ./update_openEMS.sh /opt/openEMS --disable-GUI --python --python-venv-mode venv --python-venv-dir /opt/openEMS/venv \
    && cd / \
    && rm -rf /tmp/openEMS-Project /var/lib/apt/lists/*

RUN /opt/openEMS/venv/bin/python -c "import CSXCAD, openEMS; print('CSXCAD+openEMS OK:', openEMS.openEMS())" \
    && which openEMS

WORKDIR /work
ENTRYPOINT ["/opt/openEMS/venv/bin/python", "-u"]
