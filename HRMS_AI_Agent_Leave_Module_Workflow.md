# HRMS AI Agent – Leave Module  
## Workflow Document

**Date:** 05/11/2026  
**Module:** Leave Management (Chat / Voice)  
**Scope:** Research & Workflow Design (Implementation later)

---

### 1. Objective

Build an AI Agent for HRMS so that an employee can **apply, edit, and cancel leave** using **chat or voice**, without using the normal leave form.

**Example:**  
“Apply leave on 10th November with reason family function”  
→ Agent creates a leave request in HRMS with the given details.

---

### 2. In-Scope (Phase 1)

- Apply leave via chat/voice  
- Edit existing leave request  
- Delete/Cancel leave request  
- Multi-turn clarification (ask missing details)  
- Confirmation before any write action

---

### 3. High-Level Architecture

```
Employee (Chat / Voice)
          │
          ▼
 Speech-to-Text (only for voice)
          │
          ▼
   AI Agent API (Python)
          │
          ▼
 LLM (understand intent + extract fields)
          │
          ▼
 Leave Tools
 (apply / list / update / cancel)
          │
          ▼
 HRMS Leave APIs / Leave Service
          │
          ▼
       MongoDB
```

**Key idea:**  
One shared AI Agent focused on Leave for now. The same agent design can support multiple module add-ons later without building a separate bot each time.

---

### 4. End-to-End Workflow

#### Step 1 – User Input
- **Chat:** text message  
- **Voice:** audio → converted to text (STT)

#### Step 2 – Understand Request
AI identifies:
- Action: Apply / Edit / Cancel / List  
- Fields: from date, to date, reason, leave type, leave reference  

#### Step 3 – Collect Missing Information
If anything required is missing, bot asks follow-up questions  
(e.g. leave type, end date, confirmation of date).

#### Step 4 – Confirmation
Before create/update/cancel, bot confirms:

> “Apply leave on 10 Nov 2026 for reason: family function. Confirm?”

#### Step 5 – Execute Leave Action
On confirmation, agent calls controlled Leave tools/APIs:
- Create leave  
- Update leave  
- Cancel leave  
- List my leaves (to find the right request for edit/cancel)

#### Step 6 – Response
Bot replies with success/failure and leave reference (if available).  

---

### 5. Action-wise Workflows

#### A) Apply Leave
1. User requests leave in natural language  
2. Agent extracts date(s), reason, leave type  
3. Asks for missing fields  
4. Shows confirmation  
5. Creates leave in HRMS/Mongo via Leave API/service  
6. Returns success message  

#### B) Edit Leave
1. User asks to change an existing leave  
2. Agent lists/finds matching leave(s)  
3. If multiple matches, asks user to choose  
4. Confirms changes  
5. Updates leave  
6. Returns success message  

#### C) Cancel / Delete Leave
1. User asks to cancel a leave  
2. Agent finds the leave  
3. Confirms cancellation  
4. Cancels/deletes leave as per HRMS rules  
5. Returns success message  

---

### 6. MongoDB Usage Approach

MongoDB will store leave and related data, but the AI will **not** run free/open database queries.

#### Recommended approach
```
User message
   → AI Agent (intent + fields)
   → Leave Tools / Existing Leave APIs
   → MongoDB
```

#### Why this approach
- Prevents access to other employees’ data  
- Keeps leave business rules intact (balance, overlap, approval, etc.)  
- Avoids accidental wrong updates/deletes  
- Maintains audit trail  
- Safer against prompt misuse  

#### What AI is allowed to do
- Call defined actions only: apply, list, update, cancel  
- Pass structured fields (date, reason, leave id, etc.)

#### What AI is not allowed to do
- Generate arbitrary Mongo queries  
- Direct unrestricted read/update/delete on collections  

**Note:** If Leave APIs already exist, prefer Agent → APIs → MongoDB.  
If needed, Agent → Leave Service (fixed queries) → MongoDB is also acceptable.

---

### 7. AI Capabilities to Add for Leave

| Capability | Purpose |
|------------|---------|
| Intent detection | Identify apply / edit / cancel / list |
| Entity extraction | Extract dates, reason, leave type |
| Multi-turn conversation | Ask follow-up questions |
| Confirmation layer | Prevent wrong leave submissions |
| Session memory | Remember ongoing conversation |
| Leave tools | Execute leave actions safely |
| Auth context | Use logged-in employee identity |
| Audit logging | Track AI-triggered leave actions |
| Speech-to-Text (later/same phase) | Enable voice input |

---

### 8. Security & Control Rules

1. Employee identity must come from auth token, not from user text alone  
2. Employee can access only own leave data (unless role allows more)  
3. All write actions require confirmation  
4. Validate dates, leave type, and request ownership before update/cancel  
5. Log every AI leave action for audit  

---

### 9. Chat vs Voice

| Area | Chat | Voice |
|------|------|-------|
| Input | Typed text | Voice → text |
| Leave logic | Same | Same |
| Output | Text reply | Text + optional voice reply |

Voice is an input/output channel. Core leave workflow remains the same.

---

### 10. Extensibility

This Leave workflow is designed so that **multiple modules can be added on later** to the same AI Agent platform, using the same chat/voice entry point.

---

### 11. Proposed Next Steps

1. Confirm existing Leave APIs and Mongo leave schema  
2. Finalize required leave fields (type, half-day, etc.)  
3. Confirm cancel vs hard delete behavior  
4. Start API-first implementation for Leave apply/edit/cancel  
5. Add voice support after chat flow is stable  

---

### 12. Summary

We will build an **AI Agent for HRMS**. Right now, we are creating the **Leave module** in this AI Agent so that employees can manage leave through natural chat/voice.  
The AI will understand the request dynamically, collect missing details, confirm the action, and then update HRMS through **controlled Leave APIs/tools connected to MongoDB** — without giving the AI free database access.

This keeps the experience flexible for users and safe for HR data. The same design can also support multiple module add-ons in future.

---

### 13. Note – Database / MongoDB Access

- MongoDB access may be required for this work, and DB details/access should be provided when needed.  
- However, **MongoDB will not be used directly by the AI Agent** (no free/open queries from the chatbot).  
- **First preference:** If HRMS already has Leave-related APIs (apply / edit / cancel / list), we will use those APIs first and verify the Leave module flow in the AI Agent through them.  
- **Alternate solution (if Leave APIs are not available or incomplete):** We will use a controlled Leave Service/Tool layer in the AI Agent. This layer will run only predefined, validated operations (apply, list, update, cancel) with auth checks, business rules, confirmation, and audit logging, and only then interact with MongoDB.  
- In both cases, the AI only decides the action and fields; the actual database write/read remains managed and secure.

---

**Prepared for:** Internal review  
**Status:** Draft – pending discussion  
