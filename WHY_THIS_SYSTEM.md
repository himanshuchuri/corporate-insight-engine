# This system vs. putting 10-K filings in a Claude Project

A Claude Project is the fastest way to chat with a few documents. This system is worth building when you need more than that. Both options are compared below, including where the Project wins.

## Where this system is better

| Area | This system | Claude Project |
| :--- | :--- | :--- |
| **Getting filings** | Downloads 10-Ks from the SEC by ticker and year (`POST /v1/download/10k`). No manual hunting. | You find, download and upload each PDF yourself. |
| **Scale** | Filings are chunked and indexed in Pinecone. Adding companies and years does not slow a question down. | Limited by file count, file size and the context window. Many full 10-Ks (often 100+ pages each) crowd out the conversation. |
| **Cost per question** | Each question sends only the top passages (default 8 per search, up to 5 searches) to the model. | Loaded documents take up context for every message in the chat, unless the Project falls back to retrieval. |
| **Citations you can click** | Every claim is tagged `[S#]` and links to the exact PDF page, for example `TSLA FY2024 10-K/A No. 1, p. 24`. | Answers can quote text but do not open the source PDF at the right page. |
| **Filtering** | Searches can be restricted by ticker and fiscal year, so "Tesla FY2023 revenue" does not return FY2022 text. | Relies on the model finding the right place among all uploaded text. |
| **Fiscal-year correctness** | Fiscal year comes from the filing's period-end date, and mislabelled filings can be repaired (`scripts.fix_fiscal_years`). | Whatever the file name or content implies. Easy to mix years. |
| **Amendments (10-K/A)** | Kept as separate, labelled filings. The AI is told to say when it used an amendment and to show both figures if they differ. | Not distinguished unless you name the files carefully. |
| **Saved answers** | Answers are stored (SQLite or Postgres). Similar past questions can be reused, and popular questions are shown. | Each chat is separate. No shared question history. |
| **Model choice** | Gemini (free tier), Claude, Amazon Bedrock or a local model. The user can pick on the chat screen. | Claude only. |
| **Many users** | A web app anyone can open. Add sign-in (Cognito/OIDC) and share one knowledge base. | Each person needs access to the Project. |
| **Control and data** | Your own data store, access rules and logging. Can run inside your AWS account. | Documents live in the Claude product. |
| **Extendable** | Add evaluation, hybrid keyword search, reranking, other filing types (10-Q, 8-K), APIs, or automated refresh. | Fixed feature set. |

## Where a Claude Project is better (be honest about this)

- **Zero setup.** Upload a few files and start in minutes. No servers, keys, Pinecone or deployment.
- **Small jobs.** For one company and one or two filings, a Project is simpler and good enough.
- **Whole-document reasoning.** When the full document is in context, the model can connect distant sections. This system only sees the passages that the search returned.
- **No retrieval misses.** This system's answer quality depends on search finding the right passages. Retrieval here is plain semantic search with no reranking and no evaluation set, so answer quality is not measured yet.
- **No upkeep.** You do not maintain code, indexes or infrastructure.

## When to choose which

- **Use a Claude Project** to explore one to three filings, or for a quick one-off analysis.
- **Use this system** for many companies and years, repeated questions from several people, source-page citations you can verify, controlled costs, or a product other people will use.

## Summary

The Project is a good notebook. This system is a searchable, citable, multi-user filings service. Its main advantages are automatic SEC ingestion, scale beyond the context window, page-level citations, fiscal-year and amendment handling, and freedom to choose models and hosting. The main trade-off is that you must run it and improve retrieval quality yourself.
