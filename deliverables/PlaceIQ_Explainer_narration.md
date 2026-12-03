# PlaceIQ explainer video: narration script

Read each line while its caption is on screen. Times are minutes:seconds into the video.

**00:01**  PlaceIQ: a campus-placement database where PostgreSQL itself enforces the placement policy.

**00:10**  The project in two phases: first the database, then an AI analyst on top of it.

**00:16**  It starts with one big spreadsheet. Because facts are copied across rows, it suffers anomalies.

**00:22**  Insert: a new job can’t be recorded until someone applies. Delete: remove one student and a job vanishes.

**00:29**  So each of the 15 placement rules became a database rule: CHECK, UNIQUE, foreign keys, EXCLUDE or a trigger.

**00:33**  A CGPA of 11? A CHECK constraint refuses it.

**00:36**  Applying below a job’s cut-off? A trigger checks four tables and refuses it.

**00:41**  Next, normalization: split the sheet until every fact lives in exactly one place.

**00:52**  Every table ends in BCNF; the full design has 22 tables.

**00:56**  The EER model: students apply to jobs, interview in rounds and receive offers.

**01:02**  The schema grew one reason at a time: from 1 sheet to 22 tables.

**01:06**  1NF: the skills list moves into its own table.

**01:10**  2NF: the sheet dissolves into students, companies, jobs, rounds, applications and interviews.

**01:15**  3NF: Program and Eligibility split out of chains of dependencies.

**01:19**  BCNF: every determinant is a key, and nothing is lost.

**01:22**  The EER model adds people, job subtypes, cycles, skills and offers: 19 tables.

**01:27**  Sponsors and an audit trail complete it: 22 tables, all in BCNF.

**01:31**  On top: views, triggers, a read-only role, the API and the AI.

**01:36**  Speed: on 600,000 rows, reading every row takes 72.8 ms…

**01:39**  …a composite index takes 0.16 ms…

**01:41**  …and a partial index takes 0.08 ms while being 25 times smaller.

**01:46**  The hardest rule: one accepted offer per student. Two clicks at the same instant can both pass a check.

**01:50**  A row lock makes the second wait, then refuses it. A test proves it with two real connections.

**01:57**  Now the real application, running on PostgreSQL.

**02:02**  The dashboard: placement rate, offers and CTC by sector, straight from SQL views.

**02:10**  A student applies to a job whose deadline has passed…

**02:15**  …and the trigger refuses it, inside the database, whatever app sends the request.

**02:22**  The injection lab: one malicious input, sent to an unsafe and a safe query.

**02:27**  Text pasted into SQL leaks all 180 students…

**02:31**  …while the parameterised query returns 0 rows.

**02:36**  Phase 2: an AI analyst that answers questions in plain English.

**02:42**  An executive types a question in plain English…

**02:48**  …and gets a plain answer, a chart that fits the result, and suggested follow-up questions.

**02:54**  The SQL the AI wrote, checked node by node by the validator before it ran.

**02:59**  The same query in relational algebra.

**03:03**  Every step: input guard, RAG search for context, generation, validation, sandboxed run.

**03:10**  Now let’s try to break it with a prompt injection.

**03:15**  Blocked at the input guard: it never reaches the AI model.

**03:23**  What if the AI itself is fooled into writing a DELETE? The SQL validator finds it, even hidden inside a WITH clause.

**03:28**  And if the validator had a bug, the database role still can’t write. Any one layer can fail; the next still holds.

**03:34**  Each choice has an alternative we turned down, and a reason, ready for a viva or an interview.

**03:42**  What went wrong: each problem was caught by a test, a screenshot or a live run, then fixed and re-checked.

**03:48**  Finally, every unit of the DBMS course became a working part of PlaceIQ.

**04:00**  PlaceIQ: the rulebook lives in the database. Thank you.
