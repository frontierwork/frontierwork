FROM localhost/frontierwork/linux:24.04-34aacbd4de2f

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/tdc/
WORKDIR /root/code/tdc
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
