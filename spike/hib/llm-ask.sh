#!/bin/bash
# One deterministic streamed generation; prints "time<TAB>json-token" per chunk.
curl -sN 127.0.0.1:18080/completion -d '{"prompt":"Write a long, detailed history of the Danube river, century by century.","n_predict":'"${1:-600}"',"temperature":0,"seed":1,"stream":true,"cache_prompt":false}' \
 | python3 -u "$(dirname "$0")/sse.py"
