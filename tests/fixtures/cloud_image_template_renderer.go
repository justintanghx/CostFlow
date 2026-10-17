// Pure standard-library template test helper; no Docker, network or files.
package main

import (
	"bytes"
	"encoding/json"
	"os"
	"text/template"
)

type input struct {
	Format string         `json:"format"`
	Data   map[string]any `json:"data"`
}

type output struct {
	Rendered string `json:"rendered"`
	Error    bool   `json:"error"`
}

func main() {
	var cases []input
	if json.NewDecoder(os.Stdin).Decode(&cases) != nil {
		os.Exit(2)
	}
	results := make([]output, 0, len(cases))
	for _, test := range cases {
		var buffer bytes.Buffer
		t, err := template.New("image").Option("missingkey=error").Funcs(template.FuncMap{
			"json": func(v any) (string, error) {
				data, err := json.Marshal(v)
				return string(data), err
			},
		}).Parse(test.Format)
		if err == nil {
			err = t.Execute(&buffer, test.Data)
		}
		results = append(results, output{Rendered: buffer.String(), Error: err != nil})
	}
	if json.NewEncoder(os.Stdout).Encode(results) != nil {
		os.Exit(2)
	}
}
