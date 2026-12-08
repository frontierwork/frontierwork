FROM localhost/frontierwork/linux:24.04-047c65dc806e

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/Documents/runsheet/
WORKDIR /root/Documents/runsheet
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
