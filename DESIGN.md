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
                  ┌─────────────┴─────────────┐
                  │                           │
             normal reply                   Todos
                                   (optional due period
                                    and reminder time)
                                              │
                                              ▼
                                      structured state
                                              │
                                              ▼
                                      reminder scheduler
```

The main LLM handles:
- Understanding messages
- Normal conversation
- Deciding when to use tools
- Reading and writing notes when a topic needs them
- Creating and managing todos, including their reminders, priorities and tags

At night, the same assistant reflects on the day and updates what it remembers (see Memory).

The application handles the actual structured state and scheduling.

## Memory

Memory is freeform and lightweight. The assistant should get to know me over time: who I am, what I'm working towards, what's going on in my life, and what it thinks of me. It shouldn't only remember what I explicitly tell it to.

There is no separate goals system, knowledge graph, importance score, or elaborate ontology.

### What the assistant carries

Three short sections are always in the prompt, in the assistant's own words:

| Section | Holds | Limit |
| --- | --- | --- |
| About me | Who the assistant is and how it works with me: its name, personality, interests, habits, standing instructions | 4,000 characters |
| About the user | Who I am and what it thinks of me: things that will still be true in a few months | 4,000 characters |
| Working memory | What's going on now: things that are active and will change or end | 6,000 characters |

Everything else lives in **named notes**: pages on one topic, such as `shopping-list`, `bot-feature-ideas` or what was said in a meeting with my manager. The prompt shows only each note's name and a one-line description; the assistant reads a note when it's relevant. During the day it can read, edit and write notes ("add eggs to my shopping list").

```text
read_note(name)
write_note(name, content, description?)
edit_note(name, old_text, new_text)    replaces one exact passage
delete_note(name)
```

How the assistant behaves lives in About me, not in code: the system instructions only say how the app works. About me starts from defaults written in the assistant's voice (a companion with its own view, brief replies, dates, reminders and priorities only when I give them, new tags only when I name them, lists in notes), and the nightly reflection refines them. To change how it behaves, I tell it.

This keeps the normal context small: a few thousand tokens of what matters every day, with detail out of sight until it's needed. For example, if I say:

> Remind me to buy milk tomorrow.

The assistant should simply create the todo and its reminder rather than bringing up unrelated long-term goals or personal context.

### The nightly reflection

The three sections are written only at night. Once a day, around 04:00, the assistant looks back on the day: the conversation, what happened to my todos, its sections and notes. It's the same assistant doing something else: it gets the same system prompt as during the day, followed by instructions for the reflection. It asks itself what it did and how it went, what it learned about me and my world, what has changed, and who it is becoming. Then it updates what has changed and organises its notes: it merges, splits, renames and lets go of what's no longer useful.

It edits passages by default. Apart from filling an empty section, it rewrites a whole section or note only to reorganise or condense it. Rewriting everything every night would slowly wear details away ("context collapse"); an edit leaves the rest exactly as it was.

It decides for itself what goes where, guided by the trade-offs rather than rules: the sections are always in view but cost something on every message, while a note is only found if its description makes clear when it's relevant. It writes lasting understanding, not a diary of the day.

The reflection uses a stronger reasoning model than the chat (`DREAM_MODEL`). If anything changed, it sends me a sentence or two about the day, silently, and says if it changed how it works. Every change keeps the previous version.

This is the same idea as Letta's "sleep-time compute": memory is consolidated while the user is idle, off the critical path of the conversation.

### One conversation per day

The conversation is one continuous thread that lasts a day. A successful nightly reflection ends it, and the next day starts fresh, carrying only the three sections and the notes. There's no summary of yesterday: the reflection has already kept what matters. The conversation is saved as it happens, so restarts don't lose it, and the full log is kept permanently.

## Todos

Todos are structured, short-term actionable state. Tasks and reminders are the same thing: a todo can have a due period, a reminder time, both, or neither.

For example:

> I should research something tomorrow.

The assistant creates a todo rather than storing that sentence as a long-term memory.

A todo contains:

```text
id
title
status              open | done
due period          a day, a Monday–Sunday week, a calendar month, or none
reminder time       optional
priority            none | low | medium | high
tags                zero or more, from the tag list
```

Examples:

| I say | Stored as |
| --- | --- |
| Remind me to buy milk at 5 PM | due today, reminder at 17:00 |
| Buy milk today | due today |
| Renew my passport this week | due this week |
| Pay rent this month | due this month |
| Learn Rust someday | no due date |
| Urgent: call the bank tomorrow | due tomorrow, high priority |

"What do I need to do today?" shows todos due today and todos with a reminder today. Todos due this week or this month don't show up there, but overdue todos show up everywhere.

A todo has a priority only when I state one or use a clear word for it ("urgent", "no rush"). Lists stay in date order; priority only orders todos due on the same date.

Tools:

```text
create_todo(title, due_date?, due_period?, remind_at?, priority?, tags?)
list_todos(view, filter?)     today | this_week | this_month | all | done
update_todo(id, ...)
complete_todo(id)
delete_todo(id)
```

Todos and memory are intentionally separate.

A todo represents something that needs to be done. Memory represents information worth retaining.

Completing a todo does not automatically require modifying memory, though the nightly reflection sees what happened to my todos.

### Tags

Tags are their own list, independent of todos. A tag exists from when it is created until it is deleted, whatever happens to the todos that use it.

```text
create_tag(name)
rename_tag(name, new_name)    renaming onto an existing tag merges the two
delete_tag(name)              also removes it from every todo; the todos are kept
```

The list of tags is part of the system prompt, so the assistant can reuse `shopping` for "buy eggs" without looking anything up. By default it puts an existing tag on a todo when the tag clearly fits, and only creates a new tag when I name one. A todo can only use tags that exist, which also keeps typos like `shoping` out.

Lists can be filtered by tag with space-separated terms that must all match: `work` means a todo has the tag, `!work` means it doesn't (untagged todos count). `!work` separates personal todos from work ones. The same filters work in `/today` and `/todos`. Boolean `||` and parentheses can be added on top later without changing what today's filters mean.

### Reminders

A reminder is a time attached to a todo.

For example:

> Remind me to buy milk tomorrow at 6 PM.

The LLM calls:

```text
create_todo("Buy milk", remind_at=tomorrow 18:00)
```

When the reminder time arrives, the system sends a Telegram message directly:

> Buy milk

The LLM is not invoked when the reminder fires.

This makes reminders deterministic, cheap, and reliable.

The todo stays open after its reminder is sent until I mark it done. Completing or deleting a todo cancels its reminder, and setting a new time snoozes it.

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

The default context should remain small and bounded:

```text
System instructions (only how the app works)
+ the three memory sections (About me, About the user, Working memory)
+ the list of notes (names and descriptions) and the tag list
+ today's conversation, each of my messages stamped with the time it was sent
```

The system prompt holds no clock and is rebuilt only at the start of a day, after the nightly reflection; notes and tags created during the day appear in it the next day. Everything before my newest message is therefore identical from one message to the next, so the LLM provider can serve it from its prompt cache. Today's conversation has no size limit; the nightly reflection ends it.

Most of what the assistant knows isn't in every prompt. Detail lives in notes, which it reads only when they're relevant, so it can know a lot about me without acting as though every piece of information matters to every conversation.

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