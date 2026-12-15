FROM metricsapp:lr3
USER root
RUN find /opt/metrics/WebAnalytics -mindepth 1 -delete
COPY --chown=10001:10001 . /opt/metrics/WebAnalytics
RUN install -d -o 10001 -g 10001 /opt/metrics/WebAnalytics/uploads
USER 10001:10001
