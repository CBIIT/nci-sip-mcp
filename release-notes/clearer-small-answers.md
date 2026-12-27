# Clearer answers in small cases, and an installer that repairs itself

## Changes for users

Two kinds of input that were answered until now are refused:

- **A comma in `filters.context`** of `match_data_elements` and `harmonize_data_dictionary` is an
  `invalid_request`. Send one context in each call. Before, caDSR was asked for several contexts
  without a sign.
- **An argument name that a prompt does not have** is refused as invalid parameters, and the message
  names it. Send only the names that the list of prompts gives. Before, a misspelled optional
  argument was ignored and the prompt came back without its value.

`get_concept_for_permissible_value` now shows the `beginDate` and `endDate` that caDSR gives the
value, in `permissibleValue` of each entry of `derivations`. Values that have ended are still found;
check `endDate` before you use one. An ended and a current row of the same value are now two
entries.

`get_concept_neighborhood`, and `get_concept_hierarchy` for parents, now pass on `defining`, the mark
EVS gives some parent links that are part of a concept's definition. It is in the traversal
provenance and is absent where EVS gives none; absent does not mean false.

The three prompts that read the
Shared SI graph now say what to do when the graph holds another NCIt release than EVS.

The tool descriptions now say that the name of a commons must match exactly, that an empty list of
children can mean a retired concept, and that a list caDSR leaves out is an empty list.

A page of search results that EVS says starts at another record than the one asked for is now an
error. Before, it could have repeated earlier results without a sign.

On the command line, JSON that is nested deeper than 100 levels is a usage error, not a traceback.

For operators, the local installer:

- repairs an installation whose update or removal was interrupted. Before, it refused its own directory;
- recognises its running server after a change of time zone or language;
- stops the HTTP server it starts for a check when it receives SIGTERM, and ends with exit code 143.
  The check over stdio has no such handling.

Allow the container 60 seconds to stop, not 20. A call can run for `NCI_SIP_CALL_DEADLINE_SECONDS`,
and a process killed earlier loses the audit record of that call.

In the logs, the diagnostics for a read that is too large carry hashed concept codes when the caller
is signed in, and every record stays on one line for readers that also split at special line
separators. A resource or prompt name that is no text is refused as a permission error. The operator
portal answers 503 when Git cannot read the checkout.

## Upgrade

Send one context in each `filters.context`: a client that joins several with commas must make one call
for each. Send a prompt only the argument names it lists.
Raise the stop time of your container platform if it is below the call deadline.

## Security

No advisory or CVE identifier exists.
