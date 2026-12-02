// Recorded comparison from experiments/baselines/run.py (docs/results/baselines/metrics.json).
// Same full official test sets; the baseline is trained on the official train splits.
const ROWS: [string, string, number, number][] = [
  ["Emotion · GoEmotions, 5,427 posts", "Micro-F1", 0.45546, 0.58931],
  ["", "Macro-F1", 0.28378, 0.45218],
  ["Sentiment · TweetEval, 12,284 tweets", "Accuracy", 0.59199, 0.72183],
  ["", "Macro-F1", 0.57369, 0.72405],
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
        <span className="tag">Full official test sets</span>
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
      <p className="fineprint muted">
        TF-IDF only counts which words appear; the deployed RoBERTa models read the whole sentence in context.
        The baseline is trained on the official training splits (43,410 and 45,615 examples) with no
        tuning on test data. The deployed models are pretrained by their authors and used as published.
      </p>
    </section>
  );
}
