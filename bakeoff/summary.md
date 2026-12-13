| engine | device | word_recall | word_precision | key_value_recall | mean_box_iou | mean_confidence | seconds_per_page | init_plus_first_page_s | venv_mb |
|---|---|---|---|---|---|---|---|---|---|
| easyocr | torch CUDA (RTX 3080 Ti) | 0.9386 | 0.9777 | 0.9833 | 0.7511 | 0.8553 | 0.674 | 15.7 | 4766 |
| paddle | paddlepaddle CPU | 1.0 | 1.0 | 1.0 | 0.7518 | 0.9964 | 19.681 | 30.5 | 884 |
| rapidocr | onnxruntime CPU | 1.0 | 1.0 | 1.0 | 0.8557 | 0.999 | 1.75 | 3.1 | 388 |
