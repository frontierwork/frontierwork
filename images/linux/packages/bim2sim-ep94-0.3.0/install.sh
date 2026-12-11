#!/bin/bash
set -euo pipefail

apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 install -y --no-install-recommends \
  libgl1=1.7.0-1build1 \
  libglx-mesa0=25.2.8-0ubuntu0.24.04.5 \
  libglu1-mesa=9.0.2-1.1build1 \
  libxrender1=1:0.9.10-1.1build1 \
  libxext6=2:1.3.4-1build2 \
  libsm6=2:1.2.3-1build3 \
  libice6=2:1.0.10-1build3 \
  libgomp1=14.2.0-4ubuntu2~24.04.1 \
  libgfortran5=14.2.0-4ubuntu2~24.04.1 \
  bzip2=1.0.8-5.1ubuntu0.1 \
  ca-certificates=20260816ubuntu0.24.04.2
rm -rf /var/lib/apt/lists/*

rm -rf /usr/local/EnergyPlus-9-4-0
mkdir -p /usr/local/EnergyPlus-9-4-0
tar -xzf downloads/EnergyPlus-9.4.0-998c4b761e-Linux-Ubuntu18.04-x86_64.tar.gz \
  --strip-components=1 -C /usr/local/EnergyPlus-9-4-0
rm -f downloads/EnergyPlus-9.4.0-998c4b761e-Linux-Ubuntu18.04-x86_64.tar.gz
ln -sf /usr/local/EnergyPlus-9-4-0/energyplus /usr/local/bin/energyplus
ln -sf /usr/local/EnergyPlus-9-4-0/ExpandObjects /usr/local/bin/ExpandObjects
ln -sf /usr/local/EnergyPlus-9-4-0/ReadVarsESO /usr/local/bin/ReadVarsESO
chmod -R a+rX,go-w /usr/local/EnergyPlus-9-4-0

install -m 0755 downloads/micromamba-linux-64 /usr/local/bin/micromamba
rm -f downloads/micromamba-linux-64

export MAMBA_ROOT_PREFIX=/opt/micromamba
micromamba create -y -r "$MAMBA_ROOT_PREFIX" -n bim2sim -c conda-forge --override-channels \
  python=3.11 \
  pythonocc-core=7.9.0 \
  pip \
  "setuptools<82.0.0" \
  wheel
micromamba clean --all --yes

/opt/micromamba/envs/bim2sim/bin/pip install --no-cache-dir \
  "pydantic==2.11.7" \
  "ifcopenshell==0.8.4" \
  "docopt==0.6.2" \
  "numpy==1.26.4" \
  "pandas==2.1.3" \
  "matplotlib==3.9.0" \
  "networkx==3.3" \
  "python-dateutil==2.8.2" \
  "mako==1.3.0" \
  "pint==0.22" \
  "deep-translator==1.11.4" \
  "pint-pandas==0.5" \
  "rwthcolors==0.2.4" \
  "SciencePlots==2.1.0" \
  "pillow==10.1.0" \
  "GitPython==3.1.40" \
  "svglib==1.5.1" \
  "reportlab==4.2.2" \
  "scipy==1.11.3" \
  "shapely==2.0.7" \
  "numpy-stl==3.2.0" \
  "energyplus-regressions==2.1.2" \
  "seaborn==0.13.2" \
  downloads/f61c0700f8e5247976151cc3fef1025e2c82c702.tar.gz \
  downloads/5bca379c23e1a605dc53b6c6504306dc9b81eea2.tar.gz \
  downloads/68da72e6fb9d6967438f3fecafb266e169bb331f.tar.gz \
  downloads/5f58741c5b50de440d1e145002b0bde151305ccf.tar.gz

ln -sf /opt/micromamba/envs/bim2sim/bin/python /usr/local/bin/bim2sim-python
chmod -R a+rX,go-w /opt/micromamba
