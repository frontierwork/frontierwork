FROM localhost/frontierwork/linux:24.04-7a19619ad0fe

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/verilator/
WORKDIR /root/code/verilator
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
