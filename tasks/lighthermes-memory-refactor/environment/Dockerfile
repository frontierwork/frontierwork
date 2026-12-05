FROM localhost/frontierwork/linux:24.04-35a72318a370

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/lighthermes/
WORKDIR /root/code/lighthermes
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
