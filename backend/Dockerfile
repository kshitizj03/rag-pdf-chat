FROM python:3.12-slim
WORKDIR /app

ARG REQUIREMENTS=requirements.txt
COPY requirements*.txt ./
RUN pip install --no-cache-dir -r $REQUIREMENTS

COPY . .
# /models is where compose mounts the model volume, which takes its owner from the image
RUN useradd --create-home app && install -d -o app /models
USER app
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
