# Personal AI Assistant — Design Goal

A small, self-hosted personal AI assistant that lives entirely in Telegram.

The goal is not to build a general-purpose productivity platform. It should mainly do three things well:

1. Remember useful long-term information about me.
2. Keep track of short-term tasks.
3. Remind me about things at specific times.

The assistant should feel like a persistent personal assistant rather than a collection of separate productivity tools.

## Core Architecture

Telegram is the only user interface.

```text
                         Telegram message
                                │
                                ▼
                           Main LLM
                                │
                  ┌─────────────┼─────────────┐
                  │             │             │
             normal reply     Tasks       Reminders
                                │             │
                                ▼             ▼
                           structured     structured
                              state         state
```

The main LLM handles:
- Understanding messages
- Normal conversation
- Deciding when to use tools
- Deciding what should become a memory
- Searching existing memories when relevant
- Creating, updating, and deleting memories
- Creating and managing tasks
- Creating reminders

The application handles the actual structured state and scheduling.

## Memory

Memory is freeform and lightweight.

It is intended for durable information such as:
- Long-term goals
- Preferences
- Plans
- Ideas
- Important personal context
- Things I explicitly or implicitly indicate are worth remembering

There is no separate goals system, knowledge graph, importance score, or elaborate ontology.

A long-term goal can simply be a memory entry.

The main LLM decides what is worth remembering and what the memory should say.

### Memory API

```text
search_memory(query)
create_memory(content)
update_memory(id, content)
delete_memory(id)
```

Before creating or updating a memory, the LLM can search existing memories to find related information. It can then decide whether to:
- Do nothing
- Create a new memory
- Update an existing memory
- Delete or supersede an old memory

Memories are retrieved on demand rather than automatically inserted into every conversation.

This keeps the normal context small and prevents unrelated memories from influencing ordinary responses.

For example, if I say:

> Remind me to buy milk tomorrow.

The assistant should simply create the reminder rather than bringing up unrelated long-term goals or personal context.

When I ask about something that depends on historical context, the LLM can explicitly search memory.

## Tasks

Tasks are structured, short-term actionable state.

For example:

> I should research something tomorrow.

The assistant creates a task rather than storing that sentence as a long-term memory.

A minimal task model could contain:

```text
id
title
status
due_date
```

Possible tools:

```text
create_task(...)
list_tasks(...)
update_task(...)
complete_task(...)
delete_task(...)
```

Tasks and memories are intentionally separate.

A task represents something that needs to be done. A memory represents information worth retaining.

Completing a task does not automatically require modifying memory.

## Reminders

Reminders are structured, time-based notifications.

For example:

> Remind me to buy milk tomorrow at 6 PM.

The LLM calls:

```text
create_reminder(time, "Buy milk")
```

The scheduler stores the reminder.

When the scheduled time arrives, the system sends a Telegram message directly:

> Buy milk

The LLM is not invoked when the reminder fires.

This makes reminders deterministic, cheap, and reliable.

## Scheduled Tasks / Cron

Recurring or scheduled behaviour can be added later if needed.

Examples:

```text
Every Sunday, remind me to review my tasks.
Every weekday at 8 AM, remind me to do X.
```

These should also be handled by a deterministic scheduler rather than requiring the LLM to wake up and reason at every scheduled time.

This is optional and does not need to be part of the initial version.

## Context Philosophy

The default context should remain small:

```text
System instructions
+ current date/time
+ recent conversation
```

Memories are not dumped into every prompt.

Instead, the LLM has access to:

```text
search_memory(query)
```

and decides when historical information is actually relevant.

This allows the assistant to know a lot about me without constantly acting as though every piece of information is relevant to every conversation.

## Future Optimization: Cheap Router

The first version can send every message directly to the main LLM.

Later, if usage shows that many messages are simple task or reminder requests, a cheap model can be placed in front of the main LLM.

```text
                         Telegram
                            │
                            ▼
                      Cheap Router
                         LLM
                            │
              ┌─────────────┼─────────────┐
              │             │             │
          Reminder         Task        Everything
              │             │             │
              ▼             ▼             ▼
       Cheap extraction  Cheap extraction  Main LLM
              │             │
              ▼             ▼
       Deterministic      Deterministic
          storage            storage
```

For an obvious request such as:

> Remind me to buy milk at 6 PM.

the router could classify it as a reminder and a cheap model could extract:

```json
{
  "time": "...",
  "text": "Buy milk"
}
```

The application would then create the reminder without invoking the expensive main LLM.

Likewise, a straightforward statement such as:

> I should call the bank tomorrow.

could be classified as a task and converted into structured data.

The router should be conservative. An `AMBIGUOUS` or `MAIN` outcome should fall back to the main LLM rather than risk incorrectly mutating state.

For example:

> I should probably remember to buy milk tomorrow.

could plausibly be a thought, a task, a reminder, or a request to remember something long-term. A cheap router should not confidently make that decision.

This optimization is intentionally deferred until there is evidence that the additional complexity is worthwhile. The initial implementation should remain simple.

## Overall Philosophy

The system should stay small and personal.

Its core responsibilities are:

```text
Remember things.
Keep track of things.
Remind me at specific times.
```

The LLM provides the intelligence for understanding and deciding what to do.

The application provides deterministic storage, task management, and scheduling.

Future optimizations can improve cost and efficiency without changing the fundamental architecture.