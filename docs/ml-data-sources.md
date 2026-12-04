# Источники данных и моделей ComPost ML

## Данные эксперимента v2

| Источник | Версия и лицензия | Использование |
| --- | --- | --- |
| [TU Wien, Florian Wolling и Gabor Pal](https://doi.org/10.48436/27k90-dvw73) | 1.0.0, CC BY 4.0, MD5 архива `a7bbbd61e899ede1123caa064d41fb89` | Фото бытовых органических отходов с масками примесей. 242 кадра для обучения, 79 для валидации и 122 для теста. Снимки одной даты остаются в одной части выборки. |
| [Bower Waste Annotations, Sugi Group AB](https://huggingface.co/datasets/BowerApp/bower-waste-annotations) | MIT, ревизия `d76ea26fd69100d6ceac985721e4e1aba2ebc4cd` | 160 тренировочных кадров по 40 на класс: мягкий пластик, твёрдый пластик, металл и стекло. Для проверки оставлены те же 120 кадров, что и у v1. Они исключены из обучения по ID и SHA-256 байтов фотографий. |
| [RT-DETR R18vd, PekingU](https://huggingface.co/PekingU/rtdetr_r18vd) | Apache-2.0, ревизия `ac77a11ff0170a41b771c03264987f8ce2b0d753` | Исходные веса для v1. v2 продолжает обучение чекпоинта v1 с SHA-256 `8e46e03ddaa1644e754fc79adb7242b3d75eb67c337fb75f0d3de2a79a05420b`. |

В Bower есть снимки известных примесей. Для оценки ложных тревог использованы
28 чистых кадров TU Wien. Снимки TU Wien сделаны в одном домохозяйстве,
а Bower не даёт идентификаторов съёмочных серий для проверки похожих кадров.
Оценку на компостерах ComPost ещё предстоит собрать.

## Что ещё нашли

| Источник | Назначение |
| --- | --- |
| [UC Food Waste, University of Canberra](https://github.com/CollaborativeRoboticsLab/UC-Food-Waste) | 542 кадра пищевых отходов в лаборатории, включая RGB, мультиспектральное и тепловое изображение. Источник оставлен для исследования. В репозитории авторов условия использования изображений явно не указаны. |
| [SortWaste](https://sortwaste.di.ubi.pt/) | 5 261 промышленный кадр с рамками на конвейере. Может подойти для проверки на перекрывающихся объектах. Условия повторного использования нужно сверить у авторов. |
| [ZeroWaste Contamination, Roboflow](https://universe.roboflow.com/zerowaste-data/zerowaste-contamination) | Готовый детектор металла, картона и пластика из промышленного набора. Авторы указывают в описании набора CC BY-NC 4.0. Проверка ComPost выполнена на доступном локальном ONNX MIRA. |
| [MIRA EXP-019, Jeremy341](https://huggingface.co/Jeremy341/MIRA-AI) | Готовый YOLO11n с PyTorch-чекпоинтом для дообучения и ONNX для проверки. Зафиксирована ревизия `77320d9f5f0b2bfe42ad8ef9b469052c023fd175`. В сравнении учитывались стекло, металл и пластик. |

## Сравнение на одних и тех же кадрах

| Проверка | ComPost v1 | ComPost v2 | MIRA EXP-019 |
| --- | ---: | ---: | ---: |
| TU Wien, обнаружено загрязнённых кадров | 91 / 94 | 87 / 94 | 83 / 94 |
| TU Wien, ложные тревоги на чистых кадрах | 15 / 28 | 15 / 28 | 16 / 28 |
| TU Wien, AP50 разметки | 18,8% | 20,0% | 1,5% |
| Bower, кадры с найденными примесями | 92 / 120 | 119 / 120 | — |
| Bower, кадры с рамкой при IoU ≥ 0,5 | 73 / 120 | 109 / 120 | — |

Порог каждого детектора выбран на валидации TU Wien. У v2 выбран первый из
четырёх чекпоинтов по AP50 на этой же валидации. v2 остаётся экспериментальным.

## Воспроизведение

Подготовьте каталог TU Wien по [инструкции](ml-operations.md) и распакуйте
чекпоинт v1 в `research-candidate-v1`. Загрузите закреплённый Parquet Bower
из файла `data/train-00000-of-00001.parquet`.
[Закреплённая версия Bower](https://huggingface.co/datasets/BowerApp/bower-waste-annotations/resolve/d76ea26fd69100d6ceac985721e4e1aba2ebc4cd/data/train-00000-of-00001.parquet)

```bash
python -m pip install -r requirements-ml-candidate.txt
python -m tools.prepare_bower_finetune ./research-data ./bower.parquet ./finetune-data
python -m tools.train_tuw_candidate ./finetune-data ./research-candidate-v2 --resume-from ./research-candidate-v1 --epochs 4 --batch 4 --lr-scale 0.5 --model-name compost-rt-detr-v2
python -m tools.evaluate_bower_candidate ./bower.parquet ./research-candidate-v2
python -m tools.evaluate_mira_candidate ./research-data ./mira_exp019.onnx ./mira-report.json
```

Для сравнения с готовой моделью используйте закреплённый файл ONNX MIRA.
[Экспорт MIRA EXP-019 в ONNX](https://huggingface.co/Jeremy341/MIRA-AI/resolve/77320d9f5f0b2bfe42ad8ef9b469052c023fd175/mira_exp019.onnx)

Для дообучения с весов MIRA используйте [чекпоинт PyTorch](../models/mira/mira_exp019.pt)
как стартовую модель. SHA-256 файла
`62d4663ff32f7dd5c6f89a4df008bd8d9c9e4d1025b8b3281f6df57a3105794d`.
[Исходный чекпоинт в закреплённой ревизии](https://huggingface.co/Jeremy341/MIRA-AI/resolve/77320d9f5f0b2bfe42ad8ef9b469052c023fd175/mira_exp019.pt) ·
[Лицензия MIT](../models/mira/LICENSE)
