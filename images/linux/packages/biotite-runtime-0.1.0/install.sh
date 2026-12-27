apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
    gcc=4:13.2.0-7ubuntu1 \
    libc6-dev=2.39-0ubuntu8.14 \
    python3-dev=3.12.3-0ubuntu2.1 \
    make=4.3-4.1build2 \
    pkg-config=1.8.1-2build1
rm -rf /var/lib/apt/lists/*

python3 - << "PYCODE"
import tarfile
import zipfile
from pathlib import Path

with tarfile.open("downloads/rust-1.95.0-x86_64-unknown-linux-gnu.tar.xz", "r:xz") as tf:
    tf.extractall("/tmp/rust-src", filter="data")

Path("/opt/biotite-data").mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile("downloads/biotite-2.0.0-cp312-cp312-manylinux_2_28_x86_64.whl") as zf:
    data = zf.read("biotite/structure/info/components.bcif")
    Path("/opt/biotite-data/components.bcif").write_bytes(data)
PYCODE

/tmp/rust-src/rust-1.95.0-x86_64-unknown-linux-gnu/install.sh --prefix=/opt/rust --without=rust-docs >/dev/null
rm -rf /tmp/rust-src downloads/rust-1.95.0-x86_64-unknown-linux-gnu.tar.xz downloads/biotite-2.0.0-cp312-cp312-manylinux_2_28_x86_64.whl

python3 -m venv /opt/biotite-env
timeout 180 /opt/biotite-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://pypi.org/simple -r files/requirements.txt || \
    /opt/biotite-env/bin/pip install -q --no-deps --no-cache-dir --disable-pip-version-check -i https://pypi.tuna.tsinghua.edu.cn/simple -r files/requirements.txt

printf "[global]\nno-build-isolation = true\n" > /opt/biotite-env/pip.conf

mkdir -p /opt/biotite-cargo /tmp/cargo-vendor-home /.cargo
CARGO_HOME=/tmp/cargo-vendor-home PATH="/opt/rust/bin:$PATH" \
    /opt/rust/bin/cargo vendor /opt/biotite-cargo/vendor --locked --manifest-path files/Cargo.toml >/dev/null

cat << "CARGOCFG" > /.cargo/config.toml
[source.crates-io]
replace-with = "vendored-sources"

[source.vendored-sources]
directory = "/opt/biotite-cargo/vendor"

[net]
offline = true
CARGOCFG
chmod 755 /.cargo
chmod 644 /.cargo/config.toml

PYO3_PYTHON=/opt/biotite-env/bin/python \
    CARGO_HOME=/tmp/cargo-vendor-home \
    CARGO_TARGET_DIR=/opt/biotite-cargo/target \
    PATH="/opt/rust/bin:$PATH" \
    /opt/rust/bin/cargo build --offline --locked --release --features pyo3/extension-module --manifest-path files/Cargo.toml

PYO3_PYTHON=/opt/biotite-env/bin/python \
    CARGO_HOME=/tmp/cargo-vendor-home \
    CARGO_TARGET_DIR=/opt/biotite-cargo/target \
    PATH="/opt/rust/bin:$PATH" \
    /opt/rust/bin/cargo build --offline --locked --features pyo3/extension-module --manifest-path files/Cargo.toml

rm -rf /tmp/cargo-vendor-home /opt/biotite-cargo/target/release/librust* /opt/biotite-cargo/target/debug/librust*

printf "#!/bin/sh\nexport SETUPTOOLS_SCM_PRETEND_VERSION=\"\${SETUPTOOLS_SCM_PRETEND_VERSION:-2.0.0}\"\nexec /opt/biotite-env/bin/python \"\$@\"\n" > /usr/local/bin/biotite-python
printf "#!/bin/sh\nexport PATH=\"/opt/rust/bin:\$PATH\"\nexec /opt/rust/bin/rustc \"\$@\"\n" > /usr/local/bin/rustc
printf "#!/bin/sh\nexport PATH=\"/opt/rust/bin:\$PATH\"\nexport PYO3_PYTHON=\"\${PYO3_PYTHON:-/opt/biotite-env/bin/python}\"\nexport CARGO_NET_OFFLINE=\"\${CARGO_NET_OFFLINE:-true}\"\nexec /opt/rust/bin/cargo \"\$@\"\n" > /usr/local/bin/cargo
ln -sf /opt/rust/bin/rustfmt /usr/local/bin/rustfmt
ln -sf /opt/rust/bin/cargo-clippy /usr/local/bin/cargo-clippy
ln -sf /opt/rust/bin/clippy-driver /usr/local/bin/clippy-driver
chmod 755 /usr/local/bin/biotite-python /usr/local/bin/rustc /usr/local/bin/cargo
chmod -R a+rX /opt/rust /opt/biotite-env /opt/biotite-cargo /opt/biotite-data
