FROM localhost/frontierwork/linux:24.04-c6b23254109f

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/Documents/runsheet/
WORKDIR /root/Documents/runsheet
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
