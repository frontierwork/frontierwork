FROM localhost/frontierwork/linux:24.04-fecb356eaad1

COPY entrypoint.sh setup.s[h] ready.s[h] /opt/fw-env/
COPY workspace/ /root/code/active-inference-lacan/
WORKDIR /root/code/active-inference-lacan
RUN pwd > /opt/fw-env/workdir
ENTRYPOINT ["/opt/fw-env/entrypoint.sh"]
