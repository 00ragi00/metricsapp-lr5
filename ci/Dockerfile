ARG CI_RUNTIME=metricsapp:lr3
FROM ${CI_RUNTIME}
COPY --chown=10001:10001 . .
RUN python -m pip --disable-pip-version-check check
