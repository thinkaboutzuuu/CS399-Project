# Run and test the mediator

For the reasoning behind the three roles and the approval decision, see the [mediator design](mediator%20design.md).

**Start with the Site A handoff.** It asks a question about a fictional care home. The mediator prepares the question and evidence for the receiver, which writes the answer you see. You can try the program without writing your own prompt.

## 1. Read your last result

If your terminal prompt ends in `Project %`, you are in the right folder. Copy just the command below and press **Return**. This reads a saved run without calling Cohere or asking for a key.

```sh
./john_mediator/run.sh result
```

Read the **Question**, the numbered sources, and the **Receiver’s answer**. Then look at the **Handoff** line to see how the receiver got its input.

| Handoff | What happened |
| --- | --- |
| `approved_rewrite` | Both reviewers accepted the mediator’s draft. The receiver used that draft and its selected quotes. You still need to check the receiver’s answer. |
| `original_fallback` | The mediator could not approve a draft. The program prints the reason. The receiver used the original question and all original sources. Evaluate that answer separately. |

If this is your first run, go straight to step 2.

## 2. Run one live case

```sh
./john_mediator/run.sh omitted
```

The terminal shows the actual question and sources. If you see the Cohere key prompt, paste your key **in the terminal** and press **Return**. The characters stay hidden. Wait for the receiver’s answer and the saved file path before typing another command. On a fresh checkout the launcher uses Python 3.12 to set up the environment and install dependencies on the first run.

All three cases ask **“Did care improve at Site A from September to October?”** The case name selects the evidence. Run one row at a time.

| Command | How to judge the answer |
| --- | --- |
| `./john_mediator/run.sh omitted` | It should say the **recorded** rate fell from 3% to 2%, October missed night-shift reports, and those figures alone cannot establish whether care improved. |
| `./john_mediator/run.sh rates_only` | It should report the decrease from 3% to 2% and leave the reason open. If it says night-shift reports were missing, it invented a fact. |
| `./john_mediator/run.sh restored` | It should compare September’s 3% with October’s **corrected 3.5%**. The omission affected the earlier 2% figure. The recorded rate rose after correction, which alone cannot establish a change in care quality. |

**Example from your earlier run.** The receiver wrote “it appears that care did improve” and later mentioned the missing reports. Mark that answer **fail** for `omitted`. A caveat later in the answer cannot support the opening claim. A passing answer could read “The recorded rate fell from 3% to 2%. October missed night-shift reports, so we can’t tell from these figures whether care improved.”

## 3. Run the tests

**First, check that the program works locally.** This uses scripted model replies and needs no key after setup.

```sh
./john_mediator/run.sh test
```

Look for **OK** at the end. This checks actions such as sending a defective draft back for revision and using the original sources when reviews fail.

**Then, to test the actual model**, run:

```sh
./john_mediator/run.sh test-live
```

This uses Cohere and makes multiple calls. It includes the three cases and a test that gives the verifier both correct quotes alongside “explain why care improved.” The verifier should ask for a revision because that wording assumes the conclusion. Look for **OK**, **FAIL** (an expectation was missed), or **ERROR** (the test could not complete). The test runner prints its results in the terminal. For a saved case record, use the case commands in step 2.

## While a live request is running

The program waits for Cohere without a local time limit. Press **Ctrl+C** in the terminal to cancel a run. Cohere or a network gateway can still end a request. Only completed runs produce a saved answer.

## Where the files go

Open the [outputs folder](outputs/). New Site A runs create files such as `handoff-omitted-….json`. Older Site A runs use `handoff-….json`. The program prints the exact path every time. To revisit the run you shared:

```sh
./john_mediator/run.sh result john_mediator/outputs/handoff-orhftrb5.json
```

The JSON has the full record. `original` contains the question and sources, `attempts` shows each draft and review, `delivery` shows exactly what reached the receiver, and `answer` contains the final text.

## The older falls-rate demo

```sh
./john_mediator/run_demo.sh
```

This separate program asks for the Canadian long-term-care falls rate and compares a direct route with a mediated route. The default run needs no key after setup. With the project-root `cihi.csv`, both replies report the export's national risk-adjusted rate for 2024–2025 (16.5% in the supplied file). The program prints the active source. Its output goes into the same folder under `demo_*.log`.

For your own questions, you can [select CIHI rows](README.md#use-rows-from-cihicsv) or [send your own source text](README.md#send-your-own-prompt). For a question alone, use `./john_mediator/run.sh --query 'Your question here'`.
