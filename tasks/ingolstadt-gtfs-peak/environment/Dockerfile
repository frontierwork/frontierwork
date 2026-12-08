FROM localhost/frontierwork/linux:24.04-047c65dc806e

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/ingolstadt/
WORKDIR /root/code/ingolstadt
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
