# automation/ — 오케스트레이션·게이트·워처·배치 코어

에이전트 실시간 로직 밖의 모든 자동화. 순수 로직은 stdlib 전용, 외부효과는 승인 게이트 경유.
`owner_timers.py`는 `owner-timers-off` 호스트 목록을 같은 HEAD 릴리스 승인에 묶고
선언된 agent 표식으로 타이머 정지를 보존한다. 목록·실제 disabled/inactive를 함께
관측하며 파일 삭제+새 릴리스는 이전 목록을 복구한다([소개](../docs/기능소개/형이-끈-정기-작업-유지.md)).
Q231의 예외는 `auto_write`의 릴리스 승인된 Plaud 자동 쓰기뿐이다. 아래 Plaud의 건별 카드 설명은
자동 모드가 꺼진 기본 경로이며, 켜면 동결 SHA를 확인해 같은 writer로 쓰고 공용 일일 요약에 남긴다.
`auto_write.record(kind, Entry)`·`summarize(now)`·`release_kinds(home)`는 종류별로 공유한다.
Q233의 다른 종류도 같은 원장·요약을 쓴다(`calendar`·`todo`·`obsidian`·`drive-save`·`project-board`, 종류마다 스위치 하나).
두 번째 종류 `yoodori` 는 유돌 게이트의 형 명령 잡(위키·문서·특허·전사·회의록)이며, `yoodori_gate/yoodori_jobs.py` 가
근거 좌표가 오면 그것이 형 본인의 24시간 안 글(또는 형이 버튼을 누른 질문 카드 — 노드 봇·설정 `card_bot_ids` 의 짱돌·dori-gate 봇, 카드 올린 지 24시간 안 — 이거나 설정 `lead_bot_ids` 리드 글이 가리킨 형 원문)인지 확인한 뒤에만 돌고, 좌표 없는 계정 안 쓰기는 형 Q850(2026-12-09)대로 고정 근거 짱돌로 돌며, 성공한 쓰기를 그 근거와 함께 원장에 남긴다([소개](../docs/기능소개/유돌-형-명령-통로.md)). 명시적 `kakao_relay` 설정이 있으면 옥도리의 페어 채널 전달 글도 워처 uid·소유자·원문 인용·24시간을 모두 검증해 받으며, 작업 기록에는 참조와 가장 오래된 시각만 남긴다([소개](../docs/기능소개/kakao-owner-basis.md)). 릴리스는 이 예외를 켜지 않는다.
대부분 서브패키지는 `python3 -m automation.<pkg>` 또는 `<pkg>/*_cli.py`로 실행.

기관메일 HTML 회신은 `mail_html_reply`의 기본 꺼짐 릴리스 스위치다. 호스트
`release-flags/mail-html-reply`의 정확한 `on`을 같은 HEAD 승인 표면에 묶고,
`mail_html_reply.prepare_deploy`가 설정·활성 HEAD·승인을 확인한 뒤
`mail_html_reply/deploy.sh`가 선언된 `push_file`로 agent 표식을 배치한다.
셸 설정 eval·간접 실행 예외를 추가하지 않고 기존 provenance 닫힌 문법을 지킨다.
릴리스 카드가 읽는 이 모듈은 `deploy-skill.sh`의 게이트 staging 목록에도 포함한다.
삭제+다음 릴리스는 평문 복귀이며, 꺼짐 중 시험은 형 기관주소 전용 초안만 허용한다.
[소개](../docs/기능소개/기관메일-회신-서식-유지.md).

회신 초안 맺음말 빼기는 `mail_reply_closing`의 기본 `keep` 릴리스 스위치다. 호스트
`release-flags/mail-reply-closing`의 정확한 `omit`을 같은 HEAD 승인 표면에 묶고, 선언된 `push_file`로
agent 표식을 배포·재조회한다. `draft_reply`만 그 값을 읽어 알려진 맺음 규칙 줄을 바꾸고 끝 서명 줄을 지운다.
카드 staging에는 이 모듈을 포함한다([소개](../docs/기능소개/메일-회신-맺음말-빼기.md)).

날짜만 있는 메일 일정의 종일 초안은 `mail_schedule_all_day`의 기본 꺼짐 릴리스 스위치다. 호스트
`release-flags/mail-schedule-all-day`의 정확한 `on`을 같은 HEAD 승인 표면에 묶고, 선언된 `push_file`로
agent 표식을 배포·재조회한다. 메일 `classify`가 두 일정 규칙 줄을 바꾸고, 캘린더는 메일이 넘긴 env와 표식이 함께
켜졌을 때만 시각 없는 문장을 종일 초안으로 만든다. 카드 staging에는 이 모듈을 포함한다([소개](../docs/기능소개/메일-날짜만-일정-종일-초안.md)).

기관메일 사용자 폴더 정기 수집은 `mail_user_folders`의 기본 꺼짐 릴리스 스위치다. 호스트
`release-flags/mail-user-folders`의 정확한 `on`을 같은 HEAD 승인 표면에 묶고, 선언된 `push_file`로
agent 표식 `.hermes/mail-user-folders.mode`를 배포·재조회한다. 메일 스킬은
`skills/mail/scripts/mail_user_folders_mode.py`로 표식을 읽어 휴지통·스팸·임시보관을 뺀
사용자 폴더의 최근 7일 메일을 정기 수집하고 분류·다이제스트에 포함한다. 꺼짐은 정기 수집의
받은·보낸편지함과 분류·다이제스트의 받은편지함 동작을 바이트 그대로 보존하며 프롬프트는 바꾸지 않는다.
카드 staging에는 이 모듈을 포함한다.

캘린더 기본색은 `calendar_default_color`의 기본 꺼짐 릴리스 스위치다.
`release-flags/calendar-default-color`의 정확한 Google id `1`~`11`과 HEAD를
기존 승인에 묶고, 선언된 `push_file`로 agent 표식을 배포·재조회한다.
노드 생성 초안만 그 값을 읽으며 기존 카드·초안·수정 일정은 바꾸지 않는다.
카드 staging에는 이 모듈을 포함한다([소개](../docs/기능소개/캘린더-새-일정-기본색.md)).

문서 글자 읽기는 `document_ocr`의 기본 꺼짐 릴리스 스위치다. `release-flags/document-ocr`의
정확한 `on`을 같은 HEAD 승인 표면에 묶고, 선언된 `push_file`로 agent 표식을 배포·재조회한다.
표식이 켜지면 `document_text`가 같은 모듈의 파일 넘기기 클라이언트(`~/outbox/ocr`→운영자 중계기→
`~/inbox/ocr`)를 부르며, 유돌 게이트 `mail-attachment-text`(읽기 잡, 2026-12-09부터 좌표 불필요, 쓰기 원장 없음)도 그 추출기를 쓴다.
카드 staging에는 이 모듈을 포함한다([소개](../docs/기능소개/문서-글자읽기-OCR-연결.md)).

2026-10-19 소유자 “끄지 말고 삭제”와 Q282로 메모리 예약 작업 둘과
`reminder_poller` 전체를 제거했다. `hermes-memory-off` 스위치도 제거했다.
`retired_jobs`의 필수 derived 선언이 아직 도는 타이머를 멈춘 뒤(멈춤 재조회) 유닛을 삭제하고 재조회한다.
같은 정리에서 agent의 옛 `memory_curator_watch.py`·`memory_relocate_watch.py`·`poll_reminders.py`
래퍼도 제거한다. 세 파일은 retired 선언으로 인벤토리에 남기며, 실제 제거는 필수 derived 경로가 한다.
알림 유닛 제거 확인 뒤 정확히 `state/reminders.db`·`state/milestones.yaml`만
심링크를 거부하며 삭제한다. USER.md·MEMORY.md·메모리 백업·recall은 보존한다.
기억 저장은 유돌 omo(소유자 선호·규칙은 `system/human.md`), 긴 기록은
`obsidian-request`이며 옛 기억 라우팅 패키지는 은퇴했다.

P5 제거는 `peer_retired` 승인 표면과 배포된 계정 표식으로 선택한다. `p5_remove`는
계정별 백업을 검증한 다음 유산·일시정지 잡만 지운다. `deploy_all`은 그 모드에서 peer와
Hermes 전용 선언을 수렴 대상에서 제외하고, 공급망은 owner 승인·리뷰를 유지한 채 peer
증명 단계만 생략한다. root 계정 삭제·sudoers 변경은 실행하지 않는다([소개](../docs/기능소개/p5-제거.md)).

## 서브패키지 맵
| 경로 | 역할 | wave |
|------|------|------|
| `memory_relocate/peer_mode.py` | 보존된 피어 실행자의 은퇴 설정 판독. agent 자동 삭제 생산자는 2026-10-19 제거됐다. | P5 보존 |
| `interop/` | 외부효과 게이트 + 인터롭 규약 코어 (자체 AGENTS.md 있음) | W1-5/6, W3-3 |
| `entity_preflight/` | 외부 쓰기 전 개인 고유명사 해석 계약·결정 정책·PII 감사 경계·API 재조회 상태 모델. 미확정 시 **승인 게이트가 아니라 대화 내 clarify**(`clarify.render_clarify` → `ENTITY-CLARIFY` + non-zero exit; calendar `ROUTING-CLARIFY` 선례) — 새 승인 표면·watcher 신설 금지(단위 테스트가 강제). 임계값 단일 위치=`policy.POLICY_SEED_PATH`. 호출 흐름은 `docs/guide/personal-entity-preflight.md` | 계약 |
| `repair/` | 자가수리: 진단→RED 재현→패치→샌드박스 회귀→소유자 승인→적용. `repair_cli.py`(사용자) vs `repair_ops_*`(ops 경계) 분리. raw 로그 비노출(redaction 경계), 승인 표면은 repair bot 자체 자격증명으로 연 소유자 DM 바인딩으로 검증하고 저장 레코드에서만 다시 연다(`repair_ops_discord.py`). **승인은 패치 내용에 바인딩**된다 — `repair_patch_diff.py`가 unified diff를 변경파일·라인증감으로 요약하고(요약할 수 없는 diff는 거부), `repair_patch_binding.py`가 바이트 sha256+요약을 preimage로 하는 `sha256:` 해시를 만들며, `repair_approval_render.py`가 그것을 DM으로 렌더한다(**v1 동결**, 본문 비노출·경로만 안내, 1900자 fail-closed). 요약과 신규 게시 본문 다이제스트는 레코드에 영속된다 — 워처·적용 게이트는 패치나 렌더러 없이 저장 다이제스트와 동결 읽기 문법(`repair_approval_content.py`)으로 메시지를 검증한다. 기존 바인딩을 먼저 해석하므로 이미 결정된 요청과 같은 내용의 대기 요청은 새 카드를 준비하지 않는다. 바인딩 4필드는 승인 binding 필드 **앞**에 둔다(binding이 마지막 4개여야 한다는 conformance). 보고 경계는 agent가 발급한 `repair_capability` → ops의 enum-only `repair_report_queue` → agent 소유 `repair_report_consumer`의 카드 readback·전송 → 신원·의미 영수증 순서이며, `repair_report_reconcile`이 종결 lifecycle의 누락 요청을 복구한다. **라이브 배포는 자매 rollout 계획이 소유한다.** **capability 인증 범위의 잔여 위험**: 티켓·occurrence만 인증하며 operation·사유는 ops가 결정하므로, 유효 capability당 발화 상한은 occurrence당 7건이다. | W6-1/2, RRC |
| `regression_bank/` | 회귀 뱅크 성장 + `weekly_bank.py`. 뱅크 green이어야 repair apply 허용 — 상태 UNKNOWN=fail-closed(`bank_state.allows_patch_application`) | W6-3 |
| `skill_generation/` | 반복작업 감지 → 스킬 자동 제안(주 3건 상한). `dispatch.sh`로만 W1-8 파이프라인 전달 | W6-4 |
| `selfskill_audit/` | 에이전트가 **스스로 만든** 스킬의 사후 감사. `ledger.audit(home)`이 계정 1차 스킬 루트와 `.archive`를 스캔해 `skill_review.skill_digest` 콘텐츠 해시로 created/edited/archived/restored 델타를 append-only `ledger.jsonl`에 적재하고, `report.run_once()`가 **미보고분만** 마스킹 요약으로 소유자에게 DM한 뒤 watermark(`reported_lines`)를 전진시킨다 — **전송 실패 시 전진 없음**(at-least-once). 상태는 체크아웃 밖 `~/.hermes/selfskill-audit/{state.json,ledger.jsonl}`(0700/0600)이며 git 체크아웃 안이면 거부한다. provenance는 파일 소유권이 아니라 Hermes `.usage.json`의 `created_by=agent`/`agent_created=true`로 판정하고, 확인할 수 없으면 `unverified`로 남긴다(추측하지 않는다). **승인 게이트가 아니다** — 자가 저작은 승인 없이 착지하고 이 원장은 사후에 보고할 뿐이다. cron `cron/selfskill_audit_watch.py`(agent·peer 각 09:00 no-agent), 배포 `deploy.sh` | SS-1 |
| `rag_ingest/` | 개인 RAG 인제스트. content-hash 멱등. embedding API 직접 호출 금지(파이프라인 경유). obsidian 소스 sync 실패 시 해당 source만 skip. `cron/rag_ingest_watch.py`(수동 인덱서=폴링 허용), 배포 `deploy.sh`(런타임 사본은 `deploy-manifest.txt` 에 선언된 `v2:tree` — `deploy_tree_swap` 이 워처와 같은 flock 아래 staging 검증 후 원자적으로 맞바꾼다) | W2-4 |
| `rag_stack/` | `configs/rag/` 정본을 RAG 노드 ops 사본으로 동기화한다. 기존 `rag_stack_current`가 stale인 릴리스만 `rag-mcp` 표면·트리 지문을 카드에 묶으며, 미상은 경고 후 RAG 갱신만 빼고 릴리스를 진행한다(영수증의 남은 조치). 같은 소유자 ✅ 뒤 source sync→mcp만 `--build --no-deps`→health·인증 검색 read-back을 실행하고, 실패하면 이전 이미지로 재기동·검증해 `rag_mcp_refresh`에 남긴다. `deploy.sh`는 검사 전에 `deploy_runtime.sh`의 고정 실행 함수를 로드해 그 코드도 provenance로 검증한 뒤 호출한다. 임시 파일만 옮기고 `.env.secrets` 바이트·권한은 보존한다. RAG 노드가 `hostname -s`와 같으면 관측·배포 모두 자기 SSH 없이 로컬 ops로 실행한다(`RAG_STACK_LOCAL_NODE` 공통 override). 다른 노드는 SSH/SCP 경로다. embedding 재빌드는 계속 HELD다. | KL-5 prerequisite |
| `knowledge/` | Obsidian 원천 노트·승인 wiki·개인 RAG를 묶는 읽기 전용 단일 파사드. plan→fetch→R1 rank/dedup→`knowledge-v1` 팩과 단일 출처 렌더. 쓰기·재시도·임계값 변경·새 승인 표면/워처 금지. 정본=`docs/guide/지식-계층-규약.md` | KL-1 |
| `twin_distill/` | LLM 기반 판단 근거 추출(inferred). 출력은 draft-only(위키 게이트 경유) | — |
| `twin_observe/` | 게이트 원장(ledger) 관찰 기반 판단 근거 분석(observed). advisory-only — 제안일 뿐 실행권한 아님 | — |
| `wiki_curate/` | Obsidian 원천 → 위키 초안 **제안만** 하는 배치(on-demand). `candidates.select_candidates` 가 이미 위키에 있는 내용(content sha256)·빈 본문을 걸러 사건 날짜 내림차순으로 뽑고, `distill` 이 `twin_distill.llm` 의 `LlmClient` Protocol 을 **주입 재사용**해 요약한 뒤(새 모델·예산 경로 없음), `draft.draft_argv` 가 기존 `wiki_cli draft` 게이트 argv 를 만든다. **워처·cron·새 승인 표면 없음** — 저장은 소유자 ✅. 주당 상한과 `review_after` 필수는 코드가 강제하고, 카운터는 체크아웃 밖 `~/.hermes/wiki-curate/state.json`(git 체크아웃 안이면 `StateRefused`). | KL-4 |
| `memory_curator/` | 2026-10-19 예약 작업·래퍼 삭제. 기존 정리·조회·정산 CLI와 피어가 재사용하는 원본 읽기·삭제·타입 라이브러리는 유지한다. 자동 틱은 없다. [소개](../docs/기능소개/끈-정기-작업-삭제.md) | 보존 라이브러리 |
| `memory_relocate/` | agent 예약·발견·승인 게시·실행은 삭제. 기존 CLI의 제안·상태 조회, 공유 타입·직렬화·렌더와 피어 결정 재생은 유지한다. 피어 환경·잠금은 `peer_runtime.py`를 쓰며 삭제된 agent 래퍼를 import하지 않는다. | 보존 라이브러리 |
| `plaud_sync/` | Plaud lifelog 동기화 — no-agent cron 이 plaud-mcp(`@plaud-ai/mcp@0.3.10` 고정, stdio JSON-RPC 직접 소비)로 신규 녹음을 발견해 건별 노트(요약 위+전문 아래)를 동결하고, `ApprovalKind.OBSIDIAN_WRITE` producer(`approval_gate.py`, conformance 등록)로 건별 ✅ → `obsidian_write.write_note` push → RAG 소비. 본문은 `~/.hermes/plaud-sync/notes/` 동결 + sha 바인딩(불일치=게시·push 거부). `watch_step.resolve_tick`+`effects_live.py`+`cron/plaud_sync_watch.py`(리액션 워처, Plaud 폴은 틱 내부 간격 게이트), `deploy.sh`=provenance→ops ff-pull→워처 배포→cron. 상세 `docs/기능소개/plaud-lifelog-동기화.md` | — 2026-09-02 v2: 카드가 동결 본문 `## 요약` 상위 5줄을 인용(`render.summary_preview`, 해시 불변); 형식만 바뀐 카드는 `plaud_sync_watch.py --repost-posted` 가 틱→옛 카드 삭제·planned 복귀(`repost.py`)→틱 순으로 **같은 스레드**에 재게시(`effects_live.thread_candidates` 가 `approval_thread_id` 를 재사용 후보로). 상태 조회는 스킬 `skills/plaud`(읽기 전용). 2026-09-04: `transcribing` 스테이지 — `audio.py`(presigned URL·상한 다운로드)·`transcribe.py`(순수 스텝·환경/녹음 실패 분류·클라우드 폴백)·`transcribe_live.py`(MCP·subprocess·pipeline_lock·watch.lock blocking commit); cron 은 resolve 뒤 lock 을 풀고 이 스텝을 부른다. 2026-09-04 노트 v2 양식(B안): `lifelog_fields.py`(소유자 Linter 형식 frontmatter·`## 한눈에` Dataview 필드·`## 결정 · 할 일`·접힌 `## 전문`·`yaml_scalar`·`note_timezone`) + `lifelog_extract(_live).py`(계정 모델→템플릿 뒤 공유 Codex OAuth 클라이언트(`automation/codex_llm.py`, provider `openai-codex`)로 사람·장소·결정·할 일; 초안은 LLM 미호출, `transcribe.finalize` 에서 로컬 전사로 추출, 실패는 무카운트 대기). `obsidian_write.render_note` 가 body 선두 frontmatter 를 제목 위로 올린다. 상세 `docs/기능소개/plaud-lifelog-노트-v2-양식.md`. **2026-09-15 이름 양식(A안)**: `note_paths` 가 파일명 stem 을 `YYYY-MM-DD_HHMM_<제목>`(공백 없음, `_` 구분) 으로 짓고 title·H1 = stem; 이름은 `binding.finalize` 때(remote_ref 없음) 정해지고 vault 에 쓰인 뒤 고정, 옛 노트 이관은 `rename_legacy`(dry-run 기본). 상세 `docs/기능소개/plaud-lifelog-노트-이름-양식.md` |
| `stt_eval/` | 전사 가설·소유자 편집 정답을 오디오 SHA·설정 지문으로 묶어 CER·화자 순열 CER·DER·개체 지표를 비교한다. `python3 -m automation.stt_eval`의 status/evaluate/compare/run, GPU 유휴+공유 pipeline lock, 마스킹 보고·채택 권고(자동 모델 교체 없음). `cron/stt_eval_capture_watch.py`는 Drive·Obsidian 미러를 읽어 편집을 수집하는 no-agent 수동 인덱서이며 원본·동결본을 쓰지 않는다. 원장·가설·정답은 `STT_EVAL_ROOT`로 체크아웃 밖에만 둔다. 배포 선언=`deploy-manifest.txt`, 중앙표는 emit 산출물 | transcript-accuracy |
| `plaud_sync/audio_archive.py` · `audio_manifest.py` | Drive 공용 파사드로 원본 오디오를 보관하고 검증된 SHA를 잠금 아래 비공개 원장에 기록한다. `DRIVE_PUBLISH_ENABLED=1`이면 검증·기록 전 로컬 원본 삭제 금지, 꺼져 있으면 기존 삭제 정책. 회의 Drive 워처도 같은 원장을 쓰고 전사 스냅샷을 평가 루트로 옮긴다. 외부효과는 기존 파사드·Plaud 노트 승인 경계 그대로 | transcript-accuracy |
| `project_board/` | v2 메일 분석 → 소유자 승인 카드(kind `project-board`) → 승인 데이터(SQLite) → 루프백 전용 대시보드·진행 기록. 모델은 `llm.py` 한 인터페이스(기본 `codex_llm`, 로컬 OpenAI 호환은 설정만). cron `project-board-watch`(2분)·`project-board-analyze`(30분, opt-in), 사용자 유닛 `autophagy-project-board`, 배포 `deploy.sh`. 규약 `docs/guide/프로젝트-대시보드.md` | v2 |
| `report_hub/` | `#agents-log` 콜렉터(SQLite, 봇이 거절되면 멈춰 화면에 이유를 보이고 한 시간에 한 번 확인) + 대시보드(tailnet + Basic auth, 인증 없으면 fail-closed 미기동, 읽기 전용) | W3-4 |
| `legacy_services.py` · `legacy_services/` | `report-hub-off`·`hermes-dashboard-off` 호스트 스위치의 정지를 같은 HEAD의 릴리스 승인으로 수행하고 `legacy-service-v1` 선언으로 실제 유닛까지 재조회한다. 파일 삭제+재배포로 복구하며 CLI·설정·로그인·kanban.db는 보존한다. doctor는 유돌 발신 채널을 검사하고 RAG 설정은 대화·Discord(#team·agents-log) 수집만 기본 해제한다. [소개](../docs/기능소개/hermes-유산-정리.md) | legacy-1 |
| `managed_skills/` | 관리형 스킬 발행 + 개인→그룹 제출. 제출은 personal HEAD tarball·`ManagedManifest` v1을 `approval_lifecycle`의 `skill-submit`으로 검토 요청할 뿐 자동 import하지 않으며, 관리자 `publish_cli --submission-*` 명시 실행만 기존 발행 게이트로 넘긴다 | W-F3, W-F4-B |
| `retired_jobs.py` · `retired_jobs/` | 메모리 예약 둘·알림 폴러·연구 동향 타이머의 생성 유닛, 앞 셋의 `.hermes/scripts/` 래퍼, 알림 파생 데이터, 연구 동향 잔여물(노드 스크립트·런타임·보고서·주제 파일)만 같은 릴리스의 필수 derived 선언으로 정리한다. `policy=retired`는 관측만 하므로 실제 삭제에는 쓰지 않는다. [소개](../docs/기능소개/끈-정기-작업-삭제.md) | 제거 |
| `gateway_retirement.py` · `gateway_retirement_policy.py` | 2026-10-19 소유자 결정으로 폐기한 비용 게이트웨이·09:00 지출 보고 정리. 같은 HEAD의 릴리스 승인 뒤 ops 백업 해시·유닛·포트·컨테이너 사용을 검사하고 명시한 비루트 경로만 제거한다. agent 키·미사용 제공자 블록은 원자 편집하고 나머지 바이트는 보존한다. 완료 표식 뒤 재실행은 무동작. 상세는 [기능 현황판](../docs/features.md). | 퇴역 |
| `effect_request/` | 「그 밖의 외부효과」 공용 승인 경로(2026-10-17 소유자 지시) — `python3 -m automation.effect_request request drive-save|command` 가 파일·argv 를 동결하고 kind `external-effect` 카드를 요청별 스레드에 올린다. cron `effect-request-watch`(2분)가 소유자 ✅ 에만 실행(Drive 저장은 `drive_outputs.publish` 재다운로드 sha256, 명령은 `running` 선점 후 한 번), `policy.py` 가 형만 하는 일·전용 경로 효과를 exit 4 로 거절. drive-save 는 `--file` 반복·`--folder <id>`(형만 볼 수 있는 폴더)를 카드 하나로 묶고 파일별 영수증·실패 파일만 재시도(이슈 #241, [소개](../docs/기능소개/drive-여러-파일-한-카드.md)). 폴더 트리(수십~수백 파일)는 `--manifest <staged json> --folder <부모 폴더 id>` 로 카드 한 장(`tree.py`·`drive_outputs.TreeWriter`, 덮어쓰기 없음, 같은 작업 재시도는 같은 카드, 카드 없는 저장 없음, [소개](../docs/기능소개/drive-폴더-트리-한-카드.md)). 배포 `deploy.sh`·`deploy-manifest.txt` | 2026-10-17 |
| `notes_organize/` | 노트 정리 no-agent 래퍼(실패 시 한 줄 마스킹 로그) | — |
| `final/` | F-웨이브 감사 스크립트(f1_audit/f2_quality/f4_scope) — 계획 문서 대조 검증 | F1-F4 |
| `hermes_compat/` | 벤더 Hermes 게이트웨이 호환 패치 캐리어(추적·멱등·되돌리기 가능, exact-preimage+백업+compile-gate). `manifest.json`에 5패치: (1) `patch_busy_dispatch.py`—`pre_gateway_dispatch`를 busy 진입 시 1회 발화(skill_generation 관측·meeting-gate veto 우회 수정, W6-4/W2-3). (2) `patch_busy_fifo.py`—queue 모드 owner DM 텍스트를 관련성-FIFO로 세그멘트(비관련→별도 순차 턴, 관련=마지막 물리 DM 기준 ≤1.0s 버스트 또는 reply-to-tail→tail 병합, 긴 작업 무중단), over-cap(>32)→❌+안내, depth-cap→prepend, **FIFO 드레인 후속 턴마다 자기 결과로 물리별 영수증 종결**(프레임 예외/취소 시 부모 finally가 ❌), 시작 시 크래시 미해결 영수증 reconcile. (3) `patch_discord_receipts.py`—모든 물리 DM에 👀 + 턴 완료 시 물리별 ✅/❌(공유 `receipt_apply.resolve_receipts` 멱등 경계, ledger-first) + content-free SQLite 원장(`~/.hermes/owner-dm-receipts/`). (4) `patch_public_message_policy.py`—Discord 길드 채널·스레드의 turn telemetry를 fail-closed allowlist로 최종 결과·승인 요청·질문·실패 요약·완료 통지만 보이게 한다. (5) `patch_discord_public_approval.py`—길드 채널·스레드의 실행 승인에서 명령·사유를 불투명한 보호 작업 설명으로 바꾼다. 순수로직은 `owner_dm_*`·`receipt_*` 모듈(host-tested), 주입 코드는 `hermes_compat_boot.py`(automation.__path__ 병합, interop shadow 무력화)를 거쳐 absolute import. 배포=`deploy-owner-dm.sh`(트랜잭셔널·owner-gated): preflight(복사본)→fail-closed 원장기반 drain-guard(`owner-dm-drain-check.py`)→스냅샷(소스+런타임+bytecode 캐시)+활성화+적용(`owner-dm-txn.sh`)→실패 시 모든 파일 byte-exact 롤백(`owner-dm-restore.sh`, present/absent 매니페스트)→agent+peer 독립 재시동+복구. `hermes update` 시 전 패치 재적용 필요 | W6-4/W2-3 + owner-DM |
## 루트 스크립트/모듈
- `notice_bot.py` / `notice_bot_release.py` — 노드 발신 자격증명 단일 해석·읽기 전용 신원 확인과 릴리스 호스트의 지문 바인딩·stdin 배포. ops override는 `ProtectHome` 밖 `private_root/notice-bot.json`이며 원문을 argv·계획·카드·로그에 넣지 않는다. 새 발신자는 직접 `DISCORD_BOT_TOKEN`을 읽지 않는다. [소개](../docs/기능소개/발신-봇-유돌.md).
- `deploy-skill.sh` — 스킬 배포 4단계 게이트 (SANDBOX→REVIEW→owner ✅→MOUNT). `peer_attest_mode=discord|signed`를 명시적으로 전달하고 signed 모드에서는 peer stdout의 단일 SSH 서명 레코드를 gate stdin으로 운반한다(공유 상태 없음, unset=거부). owner 결정은 시간 비만료, peer 증명만 TTL 만료 시 같은 바인딩 자동 재검증. 스킬별 실행 lease가 refresh→consume을 직렬화한다. 배포 판정=live 심링크 해시.
  - `autophagy-supply-chain-watch`의 같은 2분 틱이 미응답 `skill-deploy`를 `approval_lifecycle.remind_owner_approval`로 넘긴다. `automation/supply_chain_remind.py`는 메시지 snowflake에서 실제 게시 시각을 복원하고 `ReminderJournal`로 due 시간 구간을 claim한 뒤, 실제 전송 edge에서만 레코드의 channel을 `skill_gate_surface.surface_for(...).stored(record)`로 재검증해 원 `#approvals` 메시지의 guild 점프 링크를 전송한다(disabled/not-due/terminal은 channel·guild 조회 0). 별도 cron·승인 메시지·resolver를 만들지 않으며 전송 실패는 배포 재개 판정을 바꾸지 않는다.
  - **자가 스킬 이름 충돌 차단(SS-1)**: 배포가 계정의 자가 저작물을 덮어쓰지 못하게 `SELF-SKILL-COLLISION-BLOCK`(exit 4)으로 멈춘다. agent 쪽은 `assert_agent_root_has_no_self_skill`이 `mountpoint`로 두 토폴로지를 구분한다 — 레거시 read-only bind가 남아 있으면 governed 전건이 그 루트에 보이므로 판정을 유보하고(`governed-mount`), 반전된 뒤에는 그 루트가 자가 저작 공간뿐이라 깊이 2까지(Hermes는 자가 스킬을 카테고리 디렉터리 아래에 둔다) 동명 디렉터리를 찾으면 차단한다. peer 쪽은 `peer_skill_root_state`가 같은 루트를 샌드박스 staging과 함께 쓰므로 3분류다 — `.usage.json`이 agent-created라고 말하거나 frontmatter에 `author: autophagy-agents`가 없으면(`foreign`) 차단하고, 우리 자신의 잔여 사본만(`staging-residue`) 덮어쓴다. **읽지 못하거나 분류가 모호해도 같은 코드로 멈춘다**(fail-closed). 가드는 순수 로컬 검증 뒤·stage 1 앞에 놓여 ops 동기화·실행 lease·peer staging 어느 것도 그 전에 일어나지 않고, `--remove`는 대상이 아니다(충돌에서 **빠져나오는** 길이다). 반대 방향(자가 스킬이 배포 이름을 선점)은 Hermes `skill_manage(create)`가 어느 루트든 동명이 있으면 거부해 막는다.
- `update_trust.py` + `git_tag_signature.py` — 공개 `origin/main`과 같은 commit을 가리키는 annotated tag만 임시 bare repo에서 가져와 update trust principal로 검증한다. 미서명 head·lightweight tag·교체 전 키는 pre-convergence에서 차단하고 healthcheck 기존 티켓 경로로 사유를 낸다. **서브커맨드가 둘이고 섞지 않는다**: `resolve`는 노드의 `require_signed_updates`를 따르는 **호환용**이고(리포 안에 호출자가 없다), `resolve-signed`는 config를 아예 읽지 않고 floor·신뢰루트를 호출자에게서 받는 **인가용**이다. **root로 설치하는 경로는 반드시 후자만 쓴다** — `converge_origin_main.sh`가 `~ops/.hermes/node.toml`을 전자에 넘기던 동안, ops는 그 헬퍼에 NOPASSWD sudo 권한을 가진 채 자기 홈 파일 하나로 서명 요구를 끕 수 있었다(2026-08-21 수정). 같은 이유로 `deploy-skill.sh`도 by-value 수렴을 쓰지 않고 인자 없는 특권 헬퍼를 부른다. 상세: 소개.
- `skill_gate.py`(+`skill_gate_review.py`·`skill_gate_e2e.py` 서명 주입 E2E 경로) / `skill_review.py`(결정론적 해시 바인딩 보안 리뷰) / `skill_store.py` — 배포 승인·리뷰·레지스트리.
- `skill_gate_retire.py` — pending 레코드 **회수(retirement)**: MOUNT 성공 후 `consume`(=`(skill, hash, message_id)` compare-and-swap 삭제, 실패해도 마운트를 되돌리지 않음 — deploy-skill.sh가 `CONSUME-WARN`으로 경고만) + 소유자 결정이 소비될 수 없을 때의 감사 탈출구 `abandon`(3필드 완전 일치 강제, `logs/approval-abandons.jsonl`에 fsync 감사 후 삭제, Discord 메시지는 절대 삭제하지 않음). 요청 경로와 **같은 key lease**를 사용.
- `healthcheck.sh` + `runtime_package_probe.sh`(릴리스 밖 Python 런타임은 재귀 sha256, RAG 노드는 전체 빌드 입력과 실행 중 MCP 핵심 모듈까지 다중 노드에서 fail-closed 탐지) · `provision-agent.sh`(멱등) · `provision-skill-roots.sh`(스킬 루트 토폴로지 **반전** 프로비저너 — 멱등, root 실행: 레거시 read-only bind 해제와 fstab 2행 제거, 1차 루트를 계정 소유 0700으로, `.hub` 상태를 taps.json sha256 readback과 함께 비파괴 이관, config에 `external_dirs`+`guard_agent_created` 패치 — 기존 `skills:` 블록은 넘겨짚지 않고 `SKILLS-BLOCK-BLOCK`으로 멈춘 뒤 부족한 줄을 출력하고, 마지막에 `hermes skills list`로 external 발견을 선검증한다. peer arm은 잔여 사본을 3중 조건(이름·author 마커·repo 존재)으로만 지우고 현역 자가 스킬을 pin한다) · `peer_attest.py`(Discord 또는 `autophagy-peer-attest` namespace SSH 서명 생성·refresh) + `peer_attest_runtime.py`(CLI 입력·Discord transport·승인 표면 해석) + `peer_attestation.py`(두 모드 공유 wire contract + attestation 시각 기준 TTL·root-owned 공개키 검증기) · `deploy_execution_lock.py`(기존 `FileKeyLease` 재사용) · `bootstrap-accounts.sh` — 노드 운영·프로비저닝.
- `selfskill_root_probe.sh` — `healthcheck.sh`가 배선하는 자가 스킬 루트 토폴로지 프로브(읽기 전용): 1차 루트가 mountpoint가 아니고 계정 소유 0700인지, config에 `external_dirs` 항목과 `guard_agent_created`가 있는지 대조하고, 어긋나면 재실행·롤백 경로를 함께 낸다.
- `sudoers.d/`, `*/systemd/` — 배포 대상 권한·유닛 정의.

## 이 디렉터리의 규칙
- **cron 워처는 Discord 리액션만 폴링** (메시지/첨부는 실시간 에이전트 단독 소유 — 경쟁 소비자 금지).
  예외: 행동 없는 수동 인덱서(`rag_ingest`, `report_hub` 폴링, `managed_sync` git remote 폴링, `stt_eval`의 Drive·Obsidian 미러 교정본 수집). `stt_eval`은 비공개 평가 상태만 쓰며 Discord 메시지·첨부를 소비하지 않는다.
  별도 분류: **Discord 수신 없는 내부 큐 executor**(`repair_report_consume_watch`) — Discord 메시지·첨부를 수신하거나 폴링하지 않고, capability-bound 내부 큐를 소비해 카드 readback 뒤 보고를 송신하므로 실시간 에이전트와 경쟁 소비자를 만들지 않는다.
- **no-agent cron**: `~/.env.secrets` 자가 로드 + repo `sys.path` 래퍼 + 자식 subprocess에 자격증명 `env=` 명시 전파.
- 상세 설계 규약: docs/guide/watcher-cron-설계규약.md.
- **구독자 틱은 둘이 아니라 하나다** — `managed_sync/cron/managed_sync_watch.py`를 Hermes cron(`managed_sync/deploy.sh`)과 systemd 타이머(`managed_sync/systemd/`, 설치기 opt-in)가 함께 쓴다. 놓은 잠금·자격증명 전파·D3 경계를 배포 경로별로 다시 구현하지 말 것. 같은 tick 안에서도 skill tag fetch와 roster ref fetch는 같은 mirror를 쓰되 호출·실패 상태를 분리한다 — roster 브랜치 부재가 skill 배달을 막으면 안 된다.
