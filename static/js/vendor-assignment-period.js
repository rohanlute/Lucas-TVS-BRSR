(() => {
  const year = document.getElementById("id_reporting_year");
  const frequency = document.getElementById("id_reporting_period_type");
  const period = document.getElementById("id_reporting_period");
  const label = document.getElementById("id_reporting_period_label");
  if (!year || !frequency || !period || !label) return;

  const periods = {
    ANNUAL: [["FULL_YEAR", "Full Financial Year"]],
    QUARTERLY: [["Q1", "Q1"], ["Q2", "Q2"], ["Q3", "Q3"], ["Q4", "Q4"]],
    HALF_YEARLY: [["H1", "H1"], ["H2", "H2"]],
    CUSTOM: [["CUSTOM", "Custom period"]],
  };
  const labelPlaceholder = label.dataset.activePlaceholder || label.placeholder;

  function updatePeriods() {
    const options = periods[frequency.value];
    if (!options) {
      period.replaceChildren(new Option("Select reporting period type", ""));
      period.value = "";
      period.disabled = true;
      label.value = "";
      label.placeholder = "Select reporting period type";
      label.disabled = true;
      label.readOnly = true;
      return;
    }

    const previous = period.value;
    period.replaceChildren(...options.map(([value, text]) => new Option(text, value)));
    period.value = options.some(([value]) => value === previous) ? previous : options[0][0];
    period.disabled = false;
    label.placeholder = frequency.value === "CUSTOM" ? labelPlaceholder : "";
    label.disabled = frequency.value !== "CUSTOM";
    label.readOnly = frequency.value !== "CUSTOM";
    updateLabel();
  }

  function updateLabel() {
    const fy = year.value;
    if (!fy || frequency.value === "CUSTOM") return;
    const startYear = Number(fy.slice(0, 4));
    const selectedPeriod = period.value;
    if (frequency.value === "ANNUAL") {
      label.value = `Full Financial Year ${fy}`;
    } else if (frequency.value === "QUARTERLY") {
      const ranges = {
        Q1: ["April", "June", startYear],
        Q2: ["July", "September", startYear],
        Q3: ["October", "December", startYear],
        Q4: ["January", "March", startYear + 1],
      };
      const [first, last, calendarYear] = ranges[selectedPeriod];
      label.value = `${selectedPeriod} (${first}–${last} ${calendarYear})`;
    } else if (frequency.value === "HALF_YEARLY") {
      label.value = selectedPeriod === "H1"
        ? `H1 (April–September ${startYear})`
        : `H2 (October ${startYear}–March ${startYear + 1})`;
    }
  }

  frequency.addEventListener("change", updatePeriods);
  year.addEventListener("change", updateLabel);
  period.addEventListener("change", updateLabel);
  updatePeriods();
})();
