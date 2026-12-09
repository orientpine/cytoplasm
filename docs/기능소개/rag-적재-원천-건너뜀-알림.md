# RAG 적재 — 원천을 못 읽으면 doctor 가 알린다, Discord 는 노드 발신 봇으로 읽는다

## 무엇을

개인 RAG 적재(`rag-ingest-watch`, 10분마다)의 Discord 원천이 노드 발신 봇(도리 알림 봇)으로 #team 을 읽는다. 어느 원천이든 읽지 못하고 건너뛴 회차가 이어지면 doctor 「정기 작업」이 `rag-ingest-<원천>` 으로 알린다 — 1회부터 WARN, 6회(1시간)부터 고장.

## 왜

Discord 원천은 계정 `~/.env.secrets` 의 옛 봇 자격증명을 직접 읽고 있었다. 그 봇이 폐기되자 매 회차 `HTTP 401` 로 Discord 원천만 건너뛰었지만, 나머지 원천은 돌았으므로 잡은 exit 0(성공)이었고 doctor 도 아무 말이 없었다. 그동안 팀 채널 대화가 몇 주 동안 색인되지 않았다(2026-12-09 발견).

## 사용 시나리오

- **정상**: 발신 봇이 설치돼 있고 길드의 #team 을 읽을 수 있다 → 새 대화가 다음 회차에 적재되고, 멈춰 있던 커서부터 회차당 100건씩 따라잡는다. doctor 는 조용하다.
- **발신 봇이 길드에 없거나 권한이 없다**: Discord 원천이 `HTTP 404`/`403` 로 건너뛰어진다 → doctor 「정기 작업」에 `rag-ingest-discord(… HTTP 404 …)` WARN, 1시간이 넘으면 고장. 고장은 다른 정기 작업 고장과 같은 길(짱돌 받은편지함)로 간다.
- **발신 봇이 설치되지 않은 노드**: 예전처럼 `~/.env.secrets` 의 `DISCORD_BOT_TOKEN` 으로 읽는다.

## 관련

- 코드: `automation/rag_ingest/config.py`(자격증명 순서), `automation/rag_ingest/pipeline.py`·`statefile.py`(건너뜀 횟수 `source-health.json`), `automation/doctor/scheduled.py`(판정)
- 시험: `tests/unit/test_rag_ingest_source_health.py`
- 발신 봇 자격증명: `automation/notice_bot.py` (릴리스 승인으로만 설치)
