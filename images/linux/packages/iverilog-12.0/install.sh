apt-get -o Acquire::Retries=5 -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources -o Dir::Etc::sourceparts=- update
apt-get -o Acquire::Retries=5 -o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources -o Dir::Etc::sourceparts=- install -y --no-install-recommends iverilog=12.0-2build2
rm -rf /var/lib/apt/lists/*
