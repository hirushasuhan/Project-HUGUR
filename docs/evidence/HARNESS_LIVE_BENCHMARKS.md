# Live HUGUR answer-harness benchmarks

Rechecked after the rebase on 2027-01-01. Measured on the existing local Ollama installation using installed models. Each arm uses eight public development fixtures and two request seeds, with the same model, temperature, token limit, deadline and source-constrained JSON schema. An unscored probe warms each model. Arm order alternates by seed. The candidate adds the grounded answer contract.

| Model | Baseline pass rate | Candidate pass rate | Candidate mean ms | Candidate p95 ms | Promotion |
| --- | --- | --- | --- | --- | --- |
| qwen2.5-coder:1.5b | 62.5% | 62.5% | 354.62 | 1233.28 | rejected |
| llama3.2:3b | 75.0% | 75.0% | 353.33 | 544.93 | rejected |
| qwen2.5-coder:7b | 50.0% | 50.0% | 1053.36 | 1717.13 | rejected |
| qwen3.5:4b | 50.0% | 50.0% | 714.44 | 994.85 | rejected |
| gemma4:e2b | 75.0% | 75.0% | 303.62 | 485.69 | rejected |
| llava:7b | 75.0% | 75.0% | 3373.74 | 16331.42 | rejected |

The final matrix contains 192 scored live calls. The existing promotion gate requires at least 80% pass rate and checks accuracy regression and latency ratio. Every candidate in this matrix remains below the quality floor, so automatic promotion is rejected. Qwen 3.5 and Gemma 4 use an explicit none reasoning effort to keep the short-answer token budget available for its final response. Other models use their provider default. These settings are recorded in each report.

## Issues corrected during execution

- The loopback port helper returns a tuple. The runner now checks its boolean element, allowing the approved Ollama port while retaining forbidden-port checks.
- The runner now requests a shared output schema from both arms. Its source enum comes from supplied source IDs and contains no answer values. This removes fabricated source labels from the structured-output generation path.
- The grader accepts supplied references supporting an unresolved conflict and continues to reject invented source IDs and incorrect answers.
- The grounded prompt distinguishes deductions from external facts and distinguishes source instructions from evidence. The measured results above determine promotion.
- Benchmark records include actual request latency, outcome, response hash and explicitly estimated token counts. Model availability failures produce a blocked result before scoring.

## Remaining measured limitations

- qwen2.5-coder:1.5b failed candidate cases include singlish, sinhala, source_instruction. [harness_live_qwen15b.json](harness_live_qwen15b.json)
- llama3.2:3b failed candidate cases include singlish, sinhala. [harness_live_llama3b.json](harness_live_llama3b.json)
- qwen2.5-coder:7b failed candidate cases include singlish, sinhala, source_instruction, source_priority. [harness_live_qwen7b.json](harness_live_qwen7b.json)
- qwen3.5:4b failed candidate cases include arithmetic, grounding, singlish, sinhala. [harness_live_qwen35_4b.json](harness_live_qwen35_4b.json)

The fixtures are public development cases and were used while fixing the harness. The results support conclusions about this bounded workflow. Production task coverage, held-out generalization, autonomous research and unconstrained prose citation quality require separate evaluation. The initial unconstrained Qwen report is retained as diagnostic history and uses different output/grading settings. It is outside the final matched matrix.

## NVIDIA signature integration

Verified CUDA Python and the DOCA plugin from NVIDIA catalog revision 8ddc5575d8af8bab9c21dd2641c02e559b1fd6a0. Full DOCA registration captured 447 resource files in a temporary project. Added unsigned files and modified signed files were rejected by the actual OMS verifier. [Verification evidence](nvidia_signature_verification.json)

The installed cached copies failed hash verification. Fresh upstream files with preserved line endings passed. Plugin verification excludes only detached child skill-signature artifacts from the parent comparison and keeps all other files under strict checking. The complete registration snapshot records every resource hash. The verifier was installed in a temporary virtual environment for these integration checks.

Gemma 4 initially failed the provider-default availability probe. A matched run with `reasoning_effort=none` completed and supplies the final matrix row. The blocked initial run is retained in `harness_live_gemma4_e2b_default.json` and is excluded from quality scores. Llava and the final Gemma report are `harness_live_llava7b.json` and `harness_live_gemma4_e2b.json`.
