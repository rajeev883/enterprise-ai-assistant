# Demo video: 2 minutes

Record five short clips without sound, put them together, then read the text over them. That
is easier than doing everything in one take, and a slow answer can be cut out.

## Before you record

- **Pick a day without an eval.** An eval uses up the free daily quota that the demo needs.
- **Update the code** and start everything the video needs:

  ```
  docker compose --profile agents up -d --build --wait
  ```

- **Prepare the failover test.** This downloads and builds it, so that it starts quickly later:

  ```
  docker compose -f loadtests/docker-compose.yml --profile run pull --ignore-buildable
  docker compose -f loadtests/docker-compose.yml build
  ```

- **Open <http://localhost:8501>**, go to **Admin** and enter your admin key now, so that it
  isn't in the video. Don't reload the page after that, or you have to enter it again.
- **Try clips 1 and 2 once** without recording.
- **Hide private things:** close `.env`, Notepad, email and other tabs. Turn on Windows'
  "Do not disturb".

To record, open the **Snipping Tool** from the Start menu, choose **Record**, then **New**, and
draw a box around the page. Without that button (Windows 10), press **Windows+G** and use the Xbox Game Bar.

## The clips

Record them in this order. Clip 5 comes last because the assistant has to stop for it: 8 GB of
memory is tight for both.

### Clip 1: a question

1. On the **Chat** page, choose **Ask the documents**.
2. Click the example **How much can I spend per night on a hotel?**
3. When the answer is there, click the first source below it, so that the passage opens.

**You should see** a limit of $300 a night, and the same number in the passage.

### Clip 2: a task with an approval

1. Click **New chat** above the message box, then choose **Give the agents a task**.
2. Click the example **Read ticket 1001 and send Dana a short reply…**
3. Let the steps appear. On a free plan this can take a few minutes. Keep recording.
4. When **Send this email?** appears, wait three seconds, then click **Approve and send**.
5. Wait for **Done**.

**You should see** the agents' steps, the full email, and a short report at the end. If the
agents finish without asking you, click **New chat** and give them the task again.

### Clip 3: a budget limit

1. Open **Admin** and click your team. Write down its monthly budget.
2. Start recording. Set the budget to **0** and press Enter, tick the box below it and click **Save changes**.
3. Open **Chat**, click **New chat**, choose **Ask the documents** and click the hotel example.
4. Stop recording when the message appears.
5. **Set the budget back** on the Admin page. It works again at once.

**You should see** "This month's budget is used up".

### Clip 4: the results

Open the project's page on GitHub, scroll to **Results** and record it for 15 seconds. Do this
after the pending numbers are filled in, or don't mention those rows.

### Clip 5: a provider fails

1. Stop the assistant. Your data stays.

   ```
   docker compose --profile agents --profile observability stop
   ```

2. Start the test system. It has its own database and two mock providers, so it costs nothing.

   ```
   docker compose -f loadtests/docker-compose.yml up -d --wait
   ```

3. Open <http://localhost:3001/?from=now-2m&to=now&refresh=5s> and close the menu on the left.
4. Start recording the dashboard, then run this. It sends 50 requests a second and kills the
   main provider after 20 seconds.

   ```
   docker compose -f loadtests/docker-compose.yml run --rm -e DURATION=50 -e KILL_PRIMARY_AT=20 k6
   ```

5. Stop recording when the command is done, after about a minute.

**You should see** the blue line fall and the orange one take over, **primary** turn to
**Open** in red, and the success rate stay at or near 100%. The dashboard is up to 15 seconds behind.

To record it again, start from step 2, which brings the killed provider back. When you are happy
with it, clean up and start the assistant again:

```
docker compose -f loadtests/docker-compose.yml down -v
docker compose --profile agents up -d --wait
```

## What to say

Read slowly. In this order, it is about two minutes:

| Time | Show | Say |
|---|---|---|
| 0:00 | Clip 1, the empty chat | "This is an AI assistant for a company's employees. It answers from company documents, does small jobs, and asks before it acts." |
| 0:10 | Clip 1, answer and passage | "I ask how much I can spend on a hotel. It searches 189 documents, by meaning and by keyword. Then a second model call checks every sentence against its source, and removes what the source doesn't support. I can open the exact passage." |
| 0:32 | Clip 2, the steps | "Now a real job: answer Dana's ticket about a refused hotel bill. A supervisor plans the work. One agent looks up the rule, one writes the email, and one reviews it." |
| 0:47 | Clip 2, the approval | "Then it stops. The agents can only propose an email. The code that sends it runs after I approve, so no prompt can get around that. I approve, and the same run carries on." |
| 1:04 | Clip 5 | "Every model call goes through a gateway. Here it gets fifty requests a second, with test providers. I kill the main one. The circuit breaker opens, the backup takes over, and in the measured run all three thousand requests were still answered." |
| 1:24 | Clip 3 | "The gateway also controls cost. This team's budget is now zero, so its next request is refused, while other teams carry on." |
| 1:37 | Clip 4 | "And it is measured. The gateway adds about five milliseconds. Hybrid search with reranking finds the right passage for 81 percent of the questions, against 69 for vector search alone. The code, the tests and all results are on GitHub. Thanks for watching." |

## Put it together

[Clipchamp](https://app.clipchamp.com) is free and part of Windows 11.

1. Import the five clips and put them on the timeline in the order of the table.
2. Cut out the waiting in clips 2 and 5. Where you cut or speed something up, add the small
   text "Shortened", so that nobody takes it for the real speed.
3. For your voice, open **Record & create**, then **Audio**, and click the red microphone.
4. Export in 1080p and watch it once. Check that no key, address or email of yours is visible.
5. Upload it to YouTube as **Unlisted**: anyone with the link can watch it. The link goes at
   the top of the [README](../README.md).
