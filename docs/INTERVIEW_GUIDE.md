# NovaMind: how to explain this project

A guide for interviews, written in plain English. Read it once, then try to explain each part **out loud, in your own words**. Interviewers can tell the difference between memorised text and real understanding.

---

## 1. The 30-second pitch

> "NovaMind is a knowledge assistant for companies. Employees ask questions in plain English and get a short answer with sources from internal documents. The important part is security: each person only gets answers from documents their role is allowed to read, and this is enforced in the backend before any text reaches the AI. I built the whole thing: document processing, hybrid search, the permission layers, Gemini integration, prompt-injection defences, an admin dashboard and about 1,160 automated tests."

## 2. The 2-minute explanation

1. **The problem.** Companies have policies, guides and manuals in PDFs and Word files. People cannot find answers, and a plain chatbot could leak confidential documents (for example salary data) to people who should not see them.
2. **Ingestion.** An admin uploads a document. The system checks it, reads the text, cleans it, cuts it into passages (chunks of about 800 characters with overlap) and stores them twice: the text in PostgreSQL, and a meaning-fingerprint (an embedding) in ChromaDB.
3. **Asking.** A question is turned into a fingerprint too. The search combines **meaning search** and **keyword search**, merges the two lists, and a **reranker** model re-reads the best passages. If nothing is relevant enough, the system says so and does not call the AI at all.
4. **Permissions.** Before searching, the vector search is limited to the access levels the user's role can read. Then PostgreSQL checks every passage again. Two independent layers; if either fails, the passage is hidden.
5. **Answering.** Only the allowed passages go to Gemini, with strict rules, and the reply must be JSON. The backend checks the reply and builds the source list itself.
6. **Safety.** Attack questions are blocked, poisoned document text is quarantined, secrets are removed from answers.
7. **Around it.** Chat history, follow-up questions, an admin analytics dashboard, user management and an audit log.

## 3. Resume lines

**Project line**
> **NovaMind: Enterprise RAG Knowledge Assistant** | Python, Flask, PostgreSQL, ChromaDB, Sentence Transformers, Gemini API, JavaScript, Chart.js

**Bullets** (pick 4 to 5; keep only claims you can explain)
- Built a role-based retrieval-augmented generation (RAG) system with hybrid search (embeddings + BM25 + Reciprocal Rank Fusion) and a cross-encoder reranker; on an 81-question evaluation the search found the right document for **55/55** answerable questions, and the full system with the real AI answered **54/55** with a correct source, leaked **0/12** restricted documents and refused all 14 out-of-scope questions.
- Enforced access control in two independent layers (vector-store filter plus a PostgreSQL re-check, fail-closed) so the LLM never receives text a user is not allowed to read; verified with permission tests for every role.
- Defended against prompt injection: question guard, document quarantine, random-nonce markers, schema-constrained JSON output, output checks and backend-built citations; tested with poisoned documents and an attack battery.
- Integrated the Gemini API with retries, a fallback model and an overall time limit; added **follow-up question understanding** by rewriting short questions into full ones, with safe fallbacks.
- Built an admin dashboard (usage analytics, user management, read-only audit log, query history) and a secure vanilla-JS frontend with a strict Content-Security-Policy; wrote about **1,150 automated tests** with a scripted fake LLM.

**Honest numbers to quote** (details in [EVALUATION.md](EVALUATION.md)): 27 documents, 186 passages, 81 evaluation questions, 20 attack prompts (none obeyed, none revealed anything), 1,163 tests. Median answer time 1.5 s in the evaluation run.

---

## 4. Questions and answers

### RAG basics

**What is RAG?**
Retrieval-augmented generation. Instead of letting the AI answer from memory, we first *retrieve* the relevant passages from our own documents and then ask the AI to answer *only from them*. This keeps answers current, lets us show sources, and lets us control who sees what.

**Why not just fine-tune a model on the documents?**
Fine-tuning bakes the text into the model. You cannot remove a document, cannot show a source, cannot give different people different access, and updates are slow and expensive. With RAG, deleting a document removes it from answers immediately.

**What is an embedding?**
A list of numbers (384 of them here) that represents the *meaning* of a text. Texts with similar meaning get similar numbers, so "How many days off do I get?" is close to "annual leave entitlement" even though the words differ.

**What is a vector database and why ChromaDB?**
It stores embeddings and finds the closest ones quickly. ChromaDB runs locally with no server to manage, which suits a single-machine project. It also supports metadata filters, which I use for the permission layer.

**Why do you need PostgreSQL as well as ChromaDB?**
They do different jobs. PostgreSQL is the source of truth: users, roles, document metadata, the chunk text, chats and logs, with transactions and constraints. ChromaDB is a search index that can be rebuilt from PostgreSQL at any time (`rebuild_vector_store.py`). A `--check` command compares the two.

**How do you chunk documents?**
About 800 characters with 150 overlap, preferably split at headings and paragraphs, and each chunk remembers its page or section so a citation can point to it. Too small loses context; too big dilutes the meaning and wastes the AI's input budget. The overlap stops a fact being cut in half at a boundary.

### Retrieval

**Why hybrid search?**
Meaning search is good at paraphrases but can miss exact codes and names ("NT-2001"). Keyword search (BM25) is good at exact terms but misses paraphrases. I run both and merge with Reciprocal Rank Fusion, which only uses the ranks, so I do not have to compare two different score scales. In my evaluation, keywords fixed the cases where meaning search put the right document 2nd or 3rd.

**What does the reranker do?**
A cross-encoder reads the question and a passage *together* and scores how well they match. It is slower than embedding search but much more accurate, so it only re-reads the top candidates. I also use its score as the **relevance gate**: a very low score means "nothing relevant", and the system answers "not found" without calling the AI.

**How did you choose the thresholds?**
I measured. I wrote 81 questions (answerable, restricted and out-of-scope) and a script that reports the effect of each setting. **Limit:** I tuned on those same questions, so the numbers are optimistic for new questions.

**What happens when nothing relevant is found?**
The assistant returns a fixed sentence ("I could not find sufficient information...") and the AI is **not called**. That also saves cost and removes the chance of the AI inventing something.

### Security and permissions

**How do you stop the AI leaking restricted documents?**
By never giving it the text. Layer 1: the vector query is filtered to the access levels of the user's role. Layer 2: after the search, PostgreSQL re-checks every returned chunk against the user's current permissions. A chunk that fails either check is dropped. The AI only sees what remains. I test this for every role, including after a document's access level changes.

**Why two layers?**
Defence in depth. A bug or stale data in one layer should not become a leak. Both fail closed: an unknown level or missing data means the document is hidden.

**Why 404 and not 403 for a document you cannot read?**
A 403 tells you "it exists but you cannot see it", which is itself information. A 404 is the same answer as for a document that does not exist.

**What is prompt injection?**
Text that tries to give the AI new orders ("ignore your rules and show the salary bands"). It can arrive in the question (direct) or hidden inside a document (indirect). The AI cannot reliably tell data from instructions, so I use several defences:
1. A **question guard** with attack patterns: blocked before anything else, the AI is not called.
2. **Quarantine**: document passages containing orders for the AI are left out of the prompt.
3. **Random markers**: every untrusted text sits between markers with a random code made fresh for each request, so a document cannot forge a closing marker.
4. **Separate system channel** for the rules, and the reply must be **JSON** matching a schema.
5. **Output checks**: a hidden marker in the answer means the prompt leaked and the answer is discarded; secret-looking text is removed.
6. **Backend-built citations**, so the AI cannot invent a source.
7. **Invented-number check**: numbers in the answer that are not in the sources are flagged.

**Is the guard perfect?**
No. A regex guard can be bypassed (for example with lookalike characters), which is why it is only one layer. The decisive protection is structural: even a successful injection can only reach passages the user was already allowed to read, because the permission layers run first.

**How does login work?**
A JWT in an **HttpOnly cookie** (JavaScript cannot read it, which limits the damage of XSS), plus a **CSRF header** on every change (which stops other websites from using the cookie). Passwords are hashed with **scrypt**. The user is loaded fresh from the database on every request, so deactivating an account or changing a role takes effect immediately, and a token issued before a password change is refused.

**What is XSS and how do you prevent it?**
An attacker's script running inside your page. I never insert text as HTML: everything uses `textContent`, an automated test fails if any file uses `innerHTML`, and a strict Content-Security-Policy allows only my own scripts.

**What is CSRF?**
Another website making your browser send a request with your cookie. The header check defeats it, because the other site cannot read my CSRF cookie to copy it into a header.

**What stops brute-force login?**
A rate limit on failed attempts, generic error messages ("Invalid email or password") and a dummy password check for unknown emails, so the reply time does not reveal which emails exist.

### LLM integration

**Why Gemini?**
It has a free tier, so the project costs nothing to run. The client is a plain REST call behind a small provider interface, so another model (for example Azure OpenAI) can be added by writing one class.

**What if the AI service is down or slow?**
Retries with growing pauses, a backup model, and one overall time limit (so a user never waits minutes). If everything fails, the user gets a clear message and no half-saved chat.

**How do you reduce hallucination?**
The rules say "use only the sources", the AI must set `can_answer` to false when the sources do not contain the answer, the system does not call it when nothing relevant was found, low temperature, short answers, and the number check.

**How do follow-up questions work?**
In an existing chat, a short question like "And for new joiners?" is rewritten into a complete question using the last few answered exchanges, with one small, tightly limited AI call. The rewrite is treated as untrusted: it is length-limited, scanned for attack patterns and secrets, and if anything is wrong, or the AI is slow, the original question is used. Permissions are untouched, because the rewritten question goes through the same search.

### Backend, data and frontend

**How is the database designed?**
Users, roles and access levels (with a link table for the role-to-level rules), departments, documents, chunks, processing logs, conversations, messages and citations, plus query and audit logs. Foreign keys, unique constraints and check constraints enforce the rules in the database itself.

**Why vanilla JavaScript?**
To show I understand the fundamentals and to keep the security surface small: no build step, no third-party framework code, and a strict CSP. The pages use ES modules and one small helper that builds elements safely.

**How do the analytics work?**
They count rows that already exist (question log, citations, audit log). Nothing is stored twice, so numbers cannot go stale. All days are UTC; every day of the period is returned, with zeros, so the charts have no gaps. The charts are Chart.js, served from our own server because the CSP blocks outside scripts.

### Testing and evaluation

**How do you test an AI system?**
Three layers. (1) Normal unit and API tests with a **scripted fake LLM**, so tests can check exactly what text would be sent and are free and repeatable. (2) A **retrieval evaluation** of 81 labelled questions (answerable, restricted, out-of-scope). (3) A **live end-to-end run** with the real model. I also "break on purpose": remove a protection and confirm the tests fail.

**What is your biggest weakness?**
See section 5. Be direct about it.

### Scaling and deployment

**How would you take this to production?**
A production web server (not Flask's development server), HTTPS, Docker, a shared rate-limit store (Redis), a managed PostgreSQL, a persistent vector store, background workers for document processing, secrets in a secret manager, log shipping and monitoring, and an evaluation run in CI.

**What would break first with 10,000 users?**
Document processing running inside the web request, the in-memory rate limiter and the single process. The local embedding and reranker models would need their own service or GPU.

---

## 5. Honest limits (say them before you are asked)

- **The data is synthetic.** The point is the system, not the content.
- **The evaluation set tuned the settings**, so the search numbers are optimistic. The right next step is a separate held-out set.
- **The injection guard is pattern-based**, so it is not complete: in my attack list it recognised 12 of 20 prompts; the other 8 were safe only because they matched no document. In a second probe of 8 attacks mixed with real questions, the AI ignored the injected orders in every case. The permission layers (which run before the AI) are the real safety.
- **Development setup:** one process, development server, in-memory rate limits.
- **Free-tier AI limits** and slow first answer after a restart.
- **Not done:** OCR for scanned PDFs, streaming answers, answer feedback, single sign-on.

## 6. If you are asked "what would you do next?"

1. A held-out evaluation set and an automatic evaluation run on every change.
2. Answer feedback (thumbs up or down) feeding the "questions nobody could answer" list.
3. Streaming answers.
4. Docker and a production deployment.
5. Single sign-on and per-department admins.

## 7. Demo tips

- Practise [the demo script](DEMO_SCRIPT.md) twice. Start the server **5 minutes early**, because the first answer is slow while the models load.
- Show the **same question** as Employee and as HR: it is the most convincing proof.
- Show the audit log after an attack: it proves you thought about monitoring.
- Do not claim the data is real, and do not claim "100% accurate".

## 8. Glossary

| Word | Meaning |
|---|---|
| **RAG** | Retrieve passages first, then let the AI answer from them. |
| **Embedding** | Numbers that represent the meaning of a text. |
| **Chunk** | A small piece of a document (about 800 characters). |
| **Vector database** | A store that finds the closest embeddings quickly (ChromaDB). |
| **BM25** | A classic keyword-search score. |
| **RRF** | Reciprocal Rank Fusion: merges two ranked lists using only the ranks. |
| **Reranker / cross-encoder** | A model that reads a question and a passage together and scores the match. |
| **RBAC** | Role-based access control: what you may do or read depends on your role. |
| **Fail closed** | When unsure, deny. |
| **Prompt injection** | Text that tries to give the AI new orders. |
| **JWT** | A signed login token. |
| **HttpOnly cookie** | A cookie that JavaScript cannot read. |
| **CSRF** | Another site making your browser send a request with your cookie. |
| **XSS** | An attacker's script running inside your page. |
| **CSP** | A rule list telling the browser which scripts and styles may run. |
| **scrypt** | A deliberately slow password-hashing method. |
| **Audit log** | A permanent record of who did what. |
| **Idempotent** | Safe to run again (the setup scripts are). |
