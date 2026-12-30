# Build with: bash UI/build_image.sh -t sgp-viewer
FROM python:3.15-slim

WORKDIR /app
COPY UI/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY publication ./publication
COPY processing ./processing
COPY UI/__init__.py UI/app.py UI/database.py UI/job_launcher.py ./UI/
ENV PORT=8080
CMD ["sh","-c","streamlit run UI/app.py --server.port=${PORT:-8080} --server.address=0.0.0.0"]
