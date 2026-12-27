rustc --version | grep -q "1.95.0"
cargo --version | grep -q "1.95.0"
biotite-python -c "import numpy, biotraj, requests, msgpack, networkx, packaging, pytest, scipy, setuptools, setuptools_rust, setuptools_scm"
test -s /opt/biotite-data/components.bcif
test -f /.cargo/config.toml
test -d /opt/biotite-cargo/vendor
test -d /opt/biotite-cargo/target/debug/deps
