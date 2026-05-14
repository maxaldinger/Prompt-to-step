FROM continuumio/miniconda3:latest

# Install pythonocc-core from conda-forge.
# We use --override-channels with only conda-forge (not the spec's "-c conda-forge -c defaults")
# because pythonocc-core's full dep graph resolves on conda-forge alone, and recent conda
# versions require interactive ToS acceptance for the Anaconda commercial defaults channel,
# which would break a non-interactive Docker build.
RUN conda install -c conda-forge --override-channels pythonocc-core -y && \
    conda clean -afy

# Web app deps. anthropic, fastapi, uvicorn, python-multipart per spec.
RUN pip install --no-cache-dir \
    "anthropic>=0.40" \
    "fastapi>=0.110" \
    "uvicorn[standard]>=0.27" \
    "python-multipart>=0.0.9"

WORKDIR /app
COPY main.py generate.py index.html ./

# ANTHROPIC_API_KEY is provided at runtime (fly secrets); never bake it in.
ENV PYTHONUNBUFFERED=1

EXPOSE 8080
CMD ["/opt/conda/bin/uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8080"]
