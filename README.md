# Docker sandbox + система проверки

Запуск:
    pip install -r requirements.txt
    ./pull_images.sh                 # один раз
    uvicorn main:app --port 8000
Открыть: http://localhost:8000

Структура:
    main.py        - FastAPI, запуск кода в Docker (лимит 256 МБ)
    bridge.py      - мост: прогон тестов из judge/ внутри Docker
    judge/         - ваш проект проверки (runner.py, lang_detector.py, tasks/)
    index.html     - интерфейс
Новая задача: положить файл в judge/tasks/ по образцу merge_sort.py - она появится в списке «Проверка».
