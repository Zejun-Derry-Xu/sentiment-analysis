// Recorded comparison from experiments/baselines/run.py (docs/results/baselines/metrics.json).
// Same full official test sets; the baseline is trained on the official train splits.
const ROWS: [string, string, number, number][] = [
  ["Emotion · GoEmotions, 5,427 posts", "Micro-F1", 0.45546, 0.58931],
  ["", "Macro-F1", 0.28378, 0.45218],
  ["Sentiment · TweetEval, 12,284 tweets", "Accuracy", 0.59199, 0.72183],
  ["", "Macro-F1", 0.57369, 0.72405],
];

// Official splits (sizes from the pinned dataset revisions in docs/results).
const SPLITS: [string, string, string, string][] = [
  ["Emotion · GoEmotions (Reddit, 54,263 posts)", "43,410 · 80%", "5,426 · 10%", "5,427 · 10%"],
  ["Sentiment · TweetEval (Twitter, 59,899 tweets)", "45,615 · 76%", "2,000 · 3%", "12,284 · 21%"],
];

const pct = (v: number) => (v * 100).toFixed(1) + "%";

export function BaselineComparison() {
  return (
    <section className="distribution-panel baseline-comparison" aria-label="Comparison with a baseline">
      <div className="section-title">
        <div>
          <span className="eyebrow">DEPLOYED MODELS VS A CLASSIC BASELINE</span>
          <h2>Better on every metric.</h2>
        </div>
        <span className="tag">Recorded result · not a live run</span>
      </div>
      <table className="compare-table">
        <thead>
          <tr>
            <th>Task</th>
            <th>Metric</th>
            <th>TF-IDF + logistic regression</th>
            <th>Deployed model</th>
            <th>Gain</th>
          </tr>
        </thead>
        <tbody>
          {ROWS.map(([task, metric, base, ours]) => (
            <tr key={task + metric}>
              <th scope="row">{task}</th>
              <th scope="row">{metric}</th>
              <td className="baseline-score">{pct(base)}</td>
              <td className="our-score">{pct(ours)}</td>
              <td className="our-score">+{((ours - base) * 100).toFixed(1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3 className="split-heading">How the data was split</h3>
      <table className="compare-table split-table">
        <thead>
          <tr>
            <th>Dataset (official split)</th>
            <th>Train: TF-IDF learns from this</th>
            <th>Validation</th>
            <th>Test: both columns scored here</th>
          </tr>
        </thead>
        <tbody>
          {SPLITS.map(([name, train, val, test]) => (
            <tr key={name}>
              <th scope="row">{name}</th>
              <td>{train}</td>
              <td>{val}</td>
              <td>{test}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="fineprint muted">
        The splits come with each dataset, so the test posts are never seen in training, and the deployed models
        are scored on exactly the same test posts. Validation data is not used. The deployed models are pretrained
        by their authors and used as published. TF-IDF only counts which words appear; RoBERTa reads the whole
        sentence in context.
      </p>
    </section>
  );
}
