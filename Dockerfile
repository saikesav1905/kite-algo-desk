FROM python:3.12-slim
ENV TZ=Asia/Kolkata PYTHONUNBUFFERED=1 ALGO_DATA_DIR=/data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8501
CMD ["streamlit", "run", "kite_algo_desk.py"]
