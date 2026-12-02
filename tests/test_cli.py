"""
Tests for the command line interface.

Copyright (C) 2026 Labor Berlin – Charité Vivantes GmbH

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, version 3 of the License.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.

:author: Markus Konrad <markus.konrad@laborberlin.com>
"""

import argparse
import json
import logging
import os
import random
import sys
import tempfile
from fnmatch import fnmatchcase
from io import StringIO
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.parse import urlsplit

import pytest
import requests
from polyfactory.factories.pydantic_factory import ModelFactory

import varvis_connector
from varvis_connector import VarvisClient
from varvis_connector._cli import VarvisCLI, _CmdBase
from varvis_connector.__main__ import main
from varvis_connector.errors import VarvisError
from varvis_connector.models import (
    SnvAnnotationData,
    CnvTargetResults,
    PendingCnvData,
    QCCaseMetricsData,
    CoverageData,
    AnalysisItem,
    PersonReportItem,
    CaseReport,
    FindByInputFileNameAnalysisItem,
    AnalysisFileDownloadLinks,
    PersonData,
    PersonUpdateData,
    VirtualPanelData,
    VirtualPanelSummary,
    VarvisGene,
    VirtualPanelUpdateData,
)

from ._common import (
    MOCK_URL,
    varvis_mockapi_with_login as varvis_mockapi_with_login,
    create_varvis_mockapi_downloads,
)  # "as ..." prevents removal of fixture as "unused" by ruff linter

POLYFACTORY_RANDOM_SEED = 20260226


class SnvAnnotationDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = SnvAnnotationData


class CnvTargetResultsFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = CnvTargetResults


class PendingCnvDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = PendingCnvData


class QCCaseMetricsDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = QCCaseMetricsData


class CoverageDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = CoverageData


class AnalysisItemFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = AnalysisItem


class PersonReportItemFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = PersonReportItem


class CaseReportFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = CaseReport


class PersonDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = PersonData


class PersonUpdateDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = PersonUpdateData


class FindByInputFileNameAnalysisItemFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = FindByInputFileNameAnalysisItem


class AnalysisFileDownloadLinksFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = AnalysisFileDownloadLinks


class VirtualPanelSummaryFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = VirtualPanelSummary


class VarvisGeneFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = VarvisGene


class VirtualPanelDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = VirtualPanelData


class VirtualPanelUpdateDataFactory(ModelFactory):
    __random_seed__ = POLYFACTORY_RANDOM_SEED
    __model__ = VirtualPanelUpdateData


@pytest.mark.parametrize("factory", [AnalysisItemFactory, PendingCnvDataFactory])
@pytest.mark.parametrize("output_indent", [None, 2])
@pytest.mark.parametrize("container", ["model", "list", "dict"])
def test_write_file_output_serializes_models_on_demand(factory, container, output_indent, monkeypatch):
    """Preserve JSON output while passing the original result container to the writer."""
    # include nested models, dates, integer keys, and plain JSON values
    model = factory.build()
    model_json = model.model_dump(mode="json")
    data, expected = {
        "model": (model, model_json),
        "list": ([model, model, None, "value", 3], [model_json, model_json, None, "value", 3]),
        "dict": (
            {12: [model, {"nested": model}], "empty": []},
            {"12": [model_json, {"nested": model_json}], "empty": []},
        ),
    }[container]
    output = StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    cmd = _CmdBase(
        logger=logging.getLogger(__name__),
        client=mock.Mock(spec=VarvisClient),
        parsed_args=argparse.Namespace(output=Path("-"), output_indent=output_indent),
    )

    # ensure serialization starts with the original container instead of a prebuilt copy
    with mock.patch("varvis_connector._cli.json.dump", wraps=json.dump) as dump:
        cmd._write_file_output(data)
    assert dump.call_args.args[0] is data
    assert output.getvalue() == json.dumps(expected, indent=output_indent)


@pytest.mark.parametrize("exit_args", [[], ["--help"], ["--unknown-option"]])
@pytest.mark.parametrize("existing_output", [False, True])
def test_file_arguments_only_parse_paths(tmp_path, exit_args, existing_output):
    """Parse file arguments without opening input or creating or truncating output."""
    # use missing input and preserve any existing output through parsing and parser exits
    output_path = tmp_path / "output.json"
    input_path = tmp_path / "missing.json"
    if existing_output:
        output_path.write_text("preserve me")
    parser = argparse.ArgumentParser()
    _CmdBase._set_arguments_for_fileinput(parser, "Input JSON")
    _CmdBase._set_arguments_for_fileoutput(parser)
    args = ["--input", str(input_path), "--output", str(output_path), *exit_args]
    if exit_args:
        with pytest.raises(SystemExit):
            parser.parse_args(args)
    else:
        parsed = parser.parse_args(args)
        assert parsed.input == input_path
        assert parsed.output == output_path
    assert not input_path.exists()
    assert output_path.read_text() == "preserve me" if existing_output else not output_path.exists()


@pytest.mark.parametrize("optional_input", [False, True])
def test_file_argument_defaults_are_paths(optional_input):
    """Preserve '-' defaults for standard streams and None for optional request input."""
    # argument parsing leaves stream selection to command execution
    parser = argparse.ArgumentParser()
    _CmdBase._set_arguments_for_fileinput(parser, "Input JSON", default=None if optional_input else "-")
    _CmdBase._set_arguments_for_fileoutput(parser)
    parsed = parser.parse_args([])
    assert parsed.input == (None if optional_input else Path("-"))
    assert parsed.output == Path("-")


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["arguments", "login", "retrieval"])
def test_failed_commands_preserve_output_file(tmp_path, monkeypatch, varvis_mockapi_with_login, stream, failure):
    """Keep existing output intact when parsing, login, or retrieval fails before any records arrive."""
    # set up a command with a pre-existing output file
    further_args = ["--stream", "1"] if stream else ["1"]
    _, output_path = _set_up_cmd_args_and_env_with_output(
        tmp_path, monkeypatch, "get-snv-annotations", True, None, further_args
    )
    assert output_path is not None
    output_path.write_text("preserve me")
    if failure == "arguments":
        monkeypatch.setattr(sys, "argv", [*sys.argv, "--output-indent", "invalid"])
    elif failure == "login":
        monkeypatch.setattr(VarvisClient, "login", mock.Mock(side_effect=VarvisError("login failed")))
    else:
        varvis_mockapi_with_login.get(MOCK_URL + "api/analysis/1/annotations", status_code=400)

    # no output destination should be opened before data is available
    with pytest.raises(SystemExit):
        main()
    assert output_path.read_text() == "preserve me"


@pytest.mark.parametrize("explicit_dash", [False, True])
def test_stdout_output_routes_logs_to_stderr(capfd, monkeypatch, tmp_path, varvis_mockapi_with_login, explicit_dash):
    """Keep JSON stdout clean using path-based stream selection without test routing overrides."""
    # exercise both default stdout and an explicit '-' output argument
    further_args = ["LIMS-1", "--output", "-"] if explicit_dash else ["LIMS-1"]
    _set_up_cmd_args_and_env_with_output(tmp_path, monkeypatch, "get-internal-person-id", False, None, further_args)
    monkeypatch.delenv("TEST_WRITES_TO_STDOUT")
    varvis_mockapi_with_login.get(MOCK_URL + "api/person/LIMS-1/id", json={"success": True, "response": 123})
    main()
    captured = capfd.readouterr()
    assert json.loads(captured.out) == {"LIMS-1": 123}
    assert "Running varvis_connector" in captured.err


@pytest.mark.parametrize("stream", [False, True])
def test_successful_empty_output_replaces_existing_file(tmp_path, monkeypatch, varvis_mockapi_with_login, stream):
    """Write successful empty JSON and JSONL results instead of retaining stale output."""
    # request permits empty JSON while streaming permits an empty data array
    command = "get-snv-annotations" if stream else "request"
    further_args = ["--stream", "1"] if stream else ["/empty"]
    _, output_path = _set_up_cmd_args_and_env_with_output(tmp_path, monkeypatch, command, True, None, further_args)
    assert output_path is not None
    output_path.write_text("stale output")
    endpoint = "api/analysis/1/annotations" if stream else "empty"
    varvis_mockapi_with_login.get(MOCK_URL + endpoint, json={"data": [], "header": []} if stream else [])
    main()
    assert output_path.read_text() == ("" if stream else "[]")


def test_person_arguments_ignore_missing_input_file(tmp_path, monkeypatch, varvis_mockapi_with_login):
    """Ignore an unreadable input path when explicit person data takes precedence."""
    # an unused input path must not prevent the command from executing
    missing = tmp_path / "missing.json"
    _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "create-or-update-person",
        False,
        None,
        ["--lims-id", "LIMS-1", "--input", str(missing)],
    )
    request = varvis_mockapi_with_login.put(MOCK_URL + "api/person", json=123)
    main()
    assert request.called
    assert request.last_request.json()["id"] == "LIMS-1"
    assert not missing.exists()


def test_missing_input_is_reported_during_execution(capfd, tmp_path, monkeypatch, varvis_mockapi_with_login):
    """Report an input file error without touching the selected output file."""
    # missing files are accepted as paths during parsing and fail only when read
    _, output_path = _set_up_cmd_args_and_env_with_output(
        tmp_path, monkeypatch, "request", True, None, ["--input", str(tmp_path / "missing.json"), "/unused"]
    )
    assert output_path is not None
    output_path.write_text("preserve me")
    with pytest.raises(SystemExit) as exc_info:
        main()
    assert exc_info.value.code == 1
    assert "FileNotFoundError" in capfd.readouterr().err
    assert output_path.read_text() == "preserve me"


def test_file_input_preserves_standard_streams(monkeypatch):
    """Read stdin and write stdout without closing either standard stream."""
    # use explicit path sentinels rather than relying on stream names
    stdin, stdout = StringIO("München"), StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    cmd = _CmdBase(
        logging.getLogger(__name__),
        mock.Mock(spec=VarvisClient),
        argparse.Namespace(input=Path("-"), output=Path("-"), output_indent=None),
    )
    assert cmd._read_file_input() == "München"
    cmd._write_file_output({"city": "München"})
    assert json.loads(stdout.getvalue()) == {"city": "München"}
    assert not stdin.closed
    assert not stdout.closed


def test_file_output_closes_after_serialization_error(tmp_path):
    """Close an owned output file when JSON serialization fails."""
    # retain a handle so cleanup can be checked after a failing write
    output_path = tmp_path / "output.json"
    output = output_path.open("w")
    cmd = _CmdBase(
        logging.getLogger(__name__),
        mock.Mock(spec=VarvisClient),
        argparse.Namespace(output=output_path, output_indent=None),
    )
    with mock.patch.object(Path, "open", return_value=output):
        with mock.patch("varvis_connector._cli.json.dump", side_effect=RuntimeError("write failed")):
            with pytest.raises(RuntimeError, match="write failed"):
                cmd._write_file_output({"value": 1})
    assert output.closed


@pytest.fixture()
def monkeypatch_clean_env(monkeypatch):
    envvars = {
        "VARVIS_URL",
        "VARVIS_USER",
        "VARVIS_PASSWORD",
        "HTTPS_PROXY",
        "VARVIS_SSL_VERIFY",
        "VARVIS_CONNECT_TIMEOUT",
        "VARVIS_READ_TIMEOUT",
    }
    for var in envvars:
        if os.getenv(var) is not None:
            monkeypatch.delenv(var)

    yield monkeypatch

    monkeypatch.delenv("TEST_DONT_RUN_CMD", raising=False)
    monkeypatch.delenv("TEST_RETURN_CLI", raising=False)


def test_version(capfd, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["varvis_connector", "--version"])

    with pytest.raises(SystemExit):
        # this is normal; argparse calls system exit
        main()

    captured = capfd.readouterr()
    stdout_text = captured.out.strip()
    assert stdout_text == f"varvis_connector v{varvis_connector.__version__}"


def test_help(capfd, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["varvis_connector", "--help"])

    with pytest.raises(SystemExit):
        # this is normal; argparse calls system exit
        main()

    captured = capfd.readouterr()
    assert captured.out.strip().startswith("usage: varvis_connector [-h] ")
    assert "Passing this option may expose the password in process listings and shell history" in " ".join(
        captured.out.split()
    )


def test_password_argument_emits_security_warning(capfd, monkeypatch_clean_env):
    monkeypatch_clean_env.setenv("TEST_DONT_RUN_CMD", "1")
    monkeypatch_clean_env.setattr(
        sys,
        "argv",
        [
            "varvis_connector",
            "--api-url",
            "https://foo.com/",
            "--username",
            "testuser",
            "--password",
            "testpass",
            "check-login",
        ],
    )

    main()

    captured = capfd.readouterr()
    assert "Using --password may expose the password in process listings and shell history" in captured.out


def test_cli_disables_ssl_warnings_when_verification_is_disabled(monkeypatch_clean_env, monkeypatch):
    import urllib3.exceptions

    disable_warnings = mock.Mock()
    monkeypatch.setattr("urllib3.disable_warnings", disable_warnings)
    monkeypatch_clean_env.setenv("TEST_DONT_RUN_CMD", "1")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "varvis_connector",
            "--api-url",
            "https://foo.com/",
            "--username",
            "testuser",
            "--password",
            "testpass",
            "--disable-ssl-verify",
            "check-login",
        ],
    )

    main()

    disable_warnings.assert_called_once_with(category=urllib3.exceptions.InsecureRequestWarning)


@pytest.mark.parametrize(
    "drop_arg, set_envvar, expected_value",
    [
        ("api-url", "VARVIS_URL", "https://example.com/"),
        ("api-url", None, SystemExit),
        ("username", "VARVIS_USER", "foouser"),
        ("username", None, SystemExit),
        ("password", "VARVIS_PASSWORD", "foopw"),
        ("password", None, None),
    ],
)
def test_required_args(capfd, monkeypatch_clean_env, drop_arg, set_envvar, expected_value):
    required_args = [
        "--api-url",
        "https://foo.com/",
        "--username",
        "testuser",
        "--password",
        "testpass",
    ]

    if drop_arg:
        drop_idx = required_args.index(f"--{drop_arg}")
        required_args.pop(drop_idx)  # first pop for arg name
        required_args.pop(drop_idx)  # second pop for arg value

    if set_envvar:
        monkeypatch_clean_env.setenv(set_envvar, expected_value)

    monkeypatch_clean_env.setattr(sys, "argv", ["varvis_connector"] + required_args + ["check-login"])

    if expected_value is SystemExit:
        with pytest.raises(SystemExit):
            main()
        captured = capfd.readouterr()
        assert f'Option "{drop_arg}" is required' in captured.err
    else:
        monkeypatch_clean_env.setenv("TEST_DONT_RUN_CMD", "1")
        monkeypatch_clean_env.setenv("TEST_RETURN_CLI", "1")
        if drop_arg == "password" and set_envvar is None and expected_value is None:
            with mock.patch("getpass.getpass", return_value="secret") as mock_getpass:
                cli = main()
                mock_getpass.assert_called_once()
        else:
            cli = main()

        assert isinstance(cli, VarvisCLI)
        assert isinstance(cli._client, VarvisClient)
        assert cli._client.ssl_verify
        assert cli._client.connection_timeout == 10.0
        assert cli._client.backoff_factor_seconds == 0.5
        assert cli._client.backoff_max_tries == 5

        for i in range(0, len(required_args), 2):
            arg, val = required_args[i : i + 2]
            fieldname = arg.removeprefix("--").replace("-", "_")
            assert getattr(cli._client, fieldname) == val

        if set_envvar:
            fieldname = drop_arg.replace("-", "_")
            assert getattr(cli._client, fieldname) == expected_value


@pytest.mark.parametrize(
    "argname, argvalue, set_envvar, envvalue",
    [
        ("https-proxy", "https://proxy.example.com/", None, None),
        ("https-proxy", None, "HTTPS_PROXY", "https://proxy.example.com/"),
        (
            "https-proxy",
            "https://proxy.example.com/",
            "HTTPS_PROXY",
            "https://proxybyenv.example.com/",
        ),
        ("disable-ssl-verify", False, None, None),
        ("disable-ssl-verify", None, "VARVIS_SSL_VERIFY", "0"),
        ("connection-timeout", 1.5, None, None),
        ("connection-timeout", None, "VARVIS_CONNECTION_TIMEOUT", 1.52),
        ("connect-timeout", 1.5, None, None),
        ("connect-timeout", None, "VARVIS_CONNECT_TIMEOUT", 1.52),
        ("read-timeout", 1.5, None, None),
        ("read-timeout", None, "VARVIS_READ_TIMEOUT", 1.52),
        ("backoff-factor-seconds", 0, None, None),
        ("backoff-factor-seconds", None, "VARVIS_BACKOFF_FACTOR_SECONDS", 1.3),
        ("backoff-max-tries", 2, None, None),
        ("backoff-max-tries", None, "VARVIS_BACKOFF_MAX_TRIES", 3),
    ],
)
def test_optional_args(monkeypatch_clean_env, argname, argvalue, set_envvar, envvalue):
    args = [
        "--api-url",
        "https://foo.com/",
        "--username",
        "testuser",
        "--password",
        "testpass",
    ]

    if argvalue is not None:
        if argname == "disable-ssl-verify":
            args.append("--disable-ssl-verify")
        else:
            args.extend([f"--{argname}", str(argvalue)])

    if set_envvar is not None and envvalue is not None:
        monkeypatch_clean_env.setenv(set_envvar, str(envvalue))

    monkeypatch_clean_env.setattr(sys, "argv", ["varvis_connector"] + args + ["check-login"])

    monkeypatch_clean_env.setenv("TEST_DONT_RUN_CMD", "1")
    monkeypatch_clean_env.setenv("TEST_RETURN_CLI", "1")
    cli = main()
    fieldname = "ssl_verify" if argname == "disable-ssl-verify" else argname.replace("-", "_")

    assert isinstance(cli, VarvisCLI)
    client_val = getattr(cli._client, fieldname)
    if set_envvar and not argvalue:
        if set_envvar == "VARVIS_SSL_VERIFY":
            assert client_val is False
        else:
            assert client_val == envvalue
    else:
        if argname == "disable-ssl-verify":
            assert client_val is False
        else:
            assert client_val == argvalue


@pytest.mark.parametrize("command_args", [["check-login"], ["get-internal-person-id", "test-lims"]])
def test_check_login(capfd, monkeypatch, varvis_mockapi_with_login, command_args):
    """Successful explicit and automatic login return normally and log out."""
    # configure successful authentication and a retrieval for the automatic-login command
    args = [
        "--api-url",
        MOCK_URL,
        "--username",
        "mockuser",
        "--password",
        "mockpw",
    ]
    monkeypatch.setattr(sys, "argv", ["varvis_connector"] + args + command_args)
    varvis_mockapi_with_login.get(MOCK_URL + "api/person/test-lims/id", json={"response": 123, "success": True})

    # a normal return from the entry point results in a successful process exit
    assert main() is None

    # retrieval commands route login messages to stderr to keep stdout valid JSON
    captured = capfd.readouterr()
    log_text = captured.out + captured.err
    assert "Login successful" in log_text
    assert "Logout successful" in log_text


@pytest.mark.parametrize("command_args", [["check-login"], ["get-internal-person-id", "test-lims"]])
@pytest.mark.parametrize(
    "phase, response_options",
    [
        pytest.param("initial", {"status_code": 500}, id="initial-http-error"),
        pytest.param("initial", {}, id="initial-missing-csrf"),
        pytest.param("login", {"status_code": 403}, id="rejected-credentials"),
        pytest.param("login", {"status_code": 500}, id="login-http-error"),
        pytest.param("login", {}, id="login-missing-csrf"),
        pytest.param("initial", {"exc": requests.ConnectionError}, id="initial-connection-error"),
        pytest.param("initial", {"exc": requests.Timeout}, id="initial-timeout"),
        pytest.param("login", {"exc": requests.ConnectionError}, id="login-connection-error"),
        pytest.param("login", {"exc": requests.Timeout}, id="login-timeout"),
    ],
)
def test_login_failure_exits_with_error(monkeypatch, varvis_mockapi_with_login, command_args, phase, response_options):
    """Failed explicit and automatic login exit with status 1 before retrieving data."""
    # fail one stage of the real HTTP login flow
    monkeypatch.setenv("VARVIS_PASSWORD", "mockpw")
    monkeypatch.setattr(
        sys, "argv", ["varvis_connector", "--api-url", MOCK_URL, "--username", "mockuser"] + command_args
    )
    if phase == "initial":
        varvis_mockapi_with_login.head(MOCK_URL, **response_options)
    else:
        varvis_mockapi_with_login.post(MOCK_URL + "login", **response_options)

    # reject failed authentication even when the client reports it by returning false
    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 1
    assert all(request.url in (MOCK_URL, MOCK_URL + "login") for request in varvis_mockapi_with_login.request_history)


@pytest.mark.parametrize(
    "lims_ids_and_expected_personal_ids, output_to_file, output_indent",
    [
        ({"LIMS-1": 12345}, False, None),
        ({"LIMS-1": 12345, "LIMS-nonexistent": None, "LIMS-3": 6789}, False, None),
        ({"LIMS-1": 12345, "LIMS-nonexistent": None, "LIMS-3": 6789}, False, 2),
        ({"LIMS-nonexistent": None}, False, None),
        ({"LIMS-1": 12345, "LIMS-nonexistent": None, "LIMS-3": 6789}, True, None),
        ({"LIMS-1": 12345, "LIMS-nonexistent": None, "LIMS-3": 6789}, True, 8),
    ],
)
def test_get_internal_person_id(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_ids_and_expected_personal_ids,
    output_to_file,
    output_indent,
):
    further_args = lims_ids_and_expected_personal_ids.keys()
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-internal-person-id",
        output_to_file,
        output_indent,
        further_args,
    )

    expected_output = {}
    for lims_id, expected_personal_id in lims_ids_and_expected_personal_ids.items():
        if expected_personal_id is not None:
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/person/{lims_id}/id",
                json={"response": expected_personal_id, "success": True},
            )
            expected_output[lims_id] = expected_personal_id
        else:
            varvis_mockapi_with_login.get(MOCK_URL + f"api/person/{lims_id}/id", status_code=404)

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output or None)


@pytest.mark.parametrize("expected_exception", [VarvisError, requests.Timeout])
def test_expected_retrieval_errors_are_skipped(
    capfd, monkeypatch, tmp_path, varvis_mockapi_with_login, expected_exception
):
    """Expected API and network errors skip only the affected request."""
    # set up two retrievals and fail the first with an expected exception
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-internal-person-id",
        False,
        None,
        ["failed", "successful"],
    )

    def get_internal_person_id(_self, lims_id):
        """Return one ID and raise the selected expected exception for the other."""
        if lims_id == "failed":
            raise expected_exception("expected failure")
        return 12345

    monkeypatch.setattr(VarvisClient, "get_internal_person_id", get_internal_person_id)

    # verify partial output remains available
    _run_cmd_and_check_output(capfd, output_file, None, {"successful": 12345})


def test_unexpected_retrieval_errors_reach_top_level_handler(capfd, monkeypatch, tmp_path, varvis_mockapi_with_login):
    """Programming errors terminate the command with their traceback."""
    # set up a retrieval that raises an unexpected programming error
    _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-internal-person-id",
        False,
        None,
        ["failed"],
    )

    def get_internal_person_id(_self, _lims_id):
        """Simulate an unexpected defect in the retrieval implementation."""
        raise TypeError("unexpected programming error")

    monkeypatch.setattr(VarvisClient, "get_internal_person_id", get_internal_person_id)

    # verify the top-level handler reports the unexpected exception
    with pytest.raises(SystemExit) as exc_info:
        main()

    captured = capfd.readouterr()
    assert exc_info.value.code == 1
    assert "An error occurred while running the command" in captured.err
    assert "TypeError: unexpected programming error" in captured.err
    assert "Could not retrieve internal person ID" not in captured.err


def test_command_exit_logs_out_once(capfd, monkeypatch, tmp_path, varvis_mockapi_with_login):
    """A command that exits early must still log out exactly once."""
    # trigger a command-level exit after login with an invalid analysis ID
    _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-cnv-target-results",
        False,
        None,
        ["test-lims-id", "invalid-analysis-id"],
    )

    with pytest.raises(SystemExit) as exc_info:
        main()

    # verify the original exit code and one logout request
    assert exc_info.value.code == 1
    assert "Provided analysis IDs must all be integers" in capfd.readouterr().err
    logout_requests = [
        request for request in varvis_mockapi_with_login.request_history if request.url == MOCK_URL + "logout"
    ]
    assert len(logout_requests) == 1


@pytest.mark.parametrize(
    "analysis_ids_and_expected_data, output_to_file, output_indent",
    [
        ({1: True}, False, None),
        ({1: True, 2: True, 3: False}, False, None),
        ({1: True, 2: True, 3: False}, False, 2),
        ({2: False}, False, None),
        ({1: False, 2: True, 3: True}, True, None),
        ({1: False, 2: True, 3: True}, True, 8),
    ],
)
def test_get_snv_annotations(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    analysis_ids_and_expected_data,
    output_to_file,
    output_indent,
):
    further_args = list(map(str, analysis_ids_and_expected_data.keys()))
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-snv-annotations",
        output_to_file,
        output_indent,
        further_args,
    )

    expected_output = {}
    for a_id, expected_data in analysis_ids_and_expected_data.items():
        if expected_data:
            snv_annotation_data = SnvAnnotationDataFactory.build()
            snv_annotation_data_dict = snv_annotation_data.model_dump(mode="json")
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/analysis/{a_id}/annotations",
                json=snv_annotation_data_dict,
            )
            # keys have to be strings in JSON
            expected_output[str(a_id)] = snv_annotation_data_dict
        else:
            varvis_mockapi_with_login.get(MOCK_URL + f"api/analysis/{a_id}/annotations", status_code=400)

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output or None)


@pytest.mark.parametrize(
    "analysis_ids_and_expected_data, output_to_file",
    [
        ({1: True}, False),
        ({1: True, 2: True, 3: False}, False),
        ({2: False}, False),
        ({"not_an_int": False}, False),
        ({1: False, 2: True, 3: True}, True),
    ],
)
@pytest.mark.parametrize("cache_unavailable", [False, True])
def test_get_snv_annotations_stream(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    analysis_ids_and_expected_data,
    output_to_file,
    cache_unavailable,
):
    """Stream data-first responses as JSONL using one temporary cache per successful analysis."""
    # isolate user cache selection and simulate an unavailable cache root
    cache_home = tmp_path / "cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    if cache_unavailable:
        cache_home.write_text("not a directory")

    # observe actual cache creation without replacing the streaming implementation
    create_cache = mock.Mock(wraps=tempfile.TemporaryFile)
    monkeypatch.setattr("varvis_connector._varvis_client.tempfile.TemporaryFile", create_cache)
    # set up cli args with stream flag
    further_args = ["--stream"] + list(map(str, analysis_ids_and_expected_data.keys()))
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-snv-annotations",
        output_to_file,
        None,
        further_args,
    )

    # prepare mock responses and expected stream records
    expected_records: list[dict[str, Any]] = []
    has_success = False
    for a_id, expected_data in analysis_ids_and_expected_data.items():
        if expected_data:
            has_success = True
            snv_annotation_data = SnvAnnotationDataFactory.build()
            snv_annotation_data_dict = snv_annotation_data.model_dump(mode="json")
            data = snv_annotation_data_dict.pop("data")
            snv_annotation_data_dict = {"data": data, **snv_annotation_data_dict}
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/analysis/{a_id}/annotations",
                json=snv_annotation_data_dict,
            )
            header_keys = [
                h.get("id") or h.get("title") or f"col_{i}"
                for i, h in enumerate(snv_annotation_data_dict.get("header", []))
            ]
            for row in snv_annotation_data_dict.get("data", []):
                record = {"analysis_id": a_id}
                record.update(dict(zip(header_keys, row, strict=False)))
                expected_records.append(record)
        elif isinstance(a_id, int):
            varvis_mockapi_with_login.get(MOCK_URL + f"api/analysis/{a_id}/annotations", status_code=400)

    # execute command and verify jsonl output
    if not has_success:
        with pytest.raises(SystemExit):
            main()
        captured = capfd.readouterr()
        assert "Data retrieval failed for all requests. No data to write." in captured.err
    else:
        main()
        captured = capfd.readouterr()
        if output_file:
            assert captured.out.startswith("Running varvis_connector ")
            content = output_file.read_text().strip()
        else:
            assert captured.err.startswith("Running varvis_connector ")
            content = captured.out.strip()

        # parse both empty and nonempty output with the same assertion
        records = [json.loads(line) for line in content.splitlines()]
        assert records == expected_records

    # each successful analysis uses one cache and every valid id triggers one annotations request
    expected_call = mock.call() if cache_unavailable else mock.call(dir=cache_home / "varvis-connector")
    assert create_cache.call_args_list == [expected_call] * sum(
        bool(value) for value in analysis_ids_and_expected_data.values()
    )
    if cache_unavailable and has_success:
        warning_output = captured.out if output_file else captured.err
        assert "Falling back to the system temporary directory" in warning_output
    annotation_requests = [
        request for request in varvis_mockapi_with_login.request_history if request.url.endswith("/annotations")
    ]
    assert len(annotation_requests) == sum(isinstance(a_id, int) for a_id in analysis_ids_and_expected_data)


@pytest.mark.parametrize(
    "lims_id, analysis_ids, virt_panel_id, expect_success, output_to_file, output_indent",
    [
        ("LIMS-1", [1], None, True, False, None),
        ("LIMS-abc", [1, 2], "none", True, False, None),
        ("foobar", [1, 2], 3, True, False, None),
        ("testestest", [1], None, False, False, None),
        ("LIMS-3", [1, 2], "none", True, True, None),
        ("LIMS-99", [1, 2], 3, True, True, 2),
        ("LIMS-99", [1, 2], 3, True, True, 0),
    ],
)
def test_get_cnv_target_results(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_id,
    analysis_ids,
    virt_panel_id,
    expect_success,
    output_to_file,
    output_indent,
):
    further_args = [lims_id] + list(map(str, analysis_ids))
    if virt_panel_id is not None:
        further_args.extend(["--virtual-panel-id", str(virt_panel_id)])

    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-cnv-target-results",
        output_to_file,
        output_indent,
        further_args,
    )

    if expect_success:
        expected_output = CnvTargetResultsFactory.build().model_dump(mode="json")
        expected_err_msg = None

        varvis_mockapi_with_login.get(
            MOCK_URL + f"api/results/{lims_id}/cnv",
            json=expected_output,
        )
    else:
        varvis_mockapi_with_login.get(
            MOCK_URL + f"api/results/{lims_id}/cnv",
            status_code=404,
        )

        expected_output = None
        expected_err_msg = "Could not retrieve CNV target results for LIMS-ID"

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output, expected_err_msg)


@pytest.mark.parametrize(
    "lims_id, internal_person_id, analysis_ids, virt_panel_id, expect_success, output_to_file, output_indent",
    [
        ("LIMS-1", None, [1], None, True, False, None),
        ("LIMS-abc", None, [1, 2], "none", True, False, None),
        (None, 3, [1, 2], 3, True, False, None),
        (None, 999, [1], "none", False, False, None),
        ("LIMS-3", None, [1, 2], None, True, True, None),
        ("LIMS-99", None, [1, 2], 3, True, True, 2),
        (None, 123, [1, 2], 3, True, True, 0),
    ],
)
def test_get_pending_cnv_segments(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_id,
    internal_person_id,
    analysis_ids,
    virt_panel_id,
    expect_success,
    output_to_file,
    output_indent,
):
    if lims_id:
        further_args = ["--lims-id", lims_id]
    else:
        further_args = ["--internal-person-id", str(internal_person_id)]

    further_args += list(map(str, analysis_ids))
    if virt_panel_id is not None:
        further_args.extend(["--virtual-panel-id", str(virt_panel_id)])

    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-pending-cnv-segments",
        output_to_file,
        output_indent,
        further_args,
    )

    if expect_success:
        expected_output = PendingCnvDataFactory.build().model_dump(mode="json")
        expected_err_msg = None

        if lims_id:
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/person/{lims_id}/id",
                json={"response": 12345, "success": True},
            )
    else:
        expected_output = None
        expected_err_msg = "Could not retrieve pending CNV segments for internal person ID"

    varvis_mockapi_with_login.get(
        MOCK_URL + "pending-cnv",
        json={"response": expected_output, "success": True},
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output, expected_err_msg)


@pytest.mark.parametrize(
    "lims_ids, expect_success, output_to_file, output_indent",
    [
        (["LIMS-1"], True, False, None),
        (["LIMS-abc", "LIMS-1"], True, False, None),
        (["LIMS-99"], True, True, 2),
        (["LIMS-99"], False, True, 2),
    ],
)
def test_get_qc_case_metrics(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_ids,
    expect_success,
    output_to_file,
    output_indent,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-qc-case-metrics",
        output_to_file,
        output_indent,
        lims_ids,
    )

    if expect_success:
        expected_output = {}
        for lims_id in lims_ids:
            data = QCCaseMetricsDataFactory.build().model_dump(mode="json")
            expected_output[lims_id] = data
            mock_data = data.copy()
            metric_results = mock_data.pop("metricResults")
            mock_data["metricResults"] = {lims_id: metric_results}

            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/qualitycontrol/metrics/case/{lims_id}",
                json={"response": mock_data, "success": True},
            )
    else:
        expected_output = None
        for lims_id in lims_ids:
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/qualitycontrol/metrics/case/{lims_id}",
                status_code=400,
            )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "lims_ids, virtual_panel_id, expect_success, output_to_file, output_indent",
    [
        (["LIMS-1"], None, True, False, None),
        (["LIMS-abc", "LIMS-1"], 1, True, False, None),
        (["LIMS-99"], 2, True, True, 2),
        (["LIMS-99"], "none", False, True, 2),
    ],
)
def test_get_coverage_data(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_ids,
    virtual_panel_id,
    expect_success,
    output_to_file,
    output_indent,
):
    further_args = []
    if virtual_panel_id is not None:
        further_args.extend(["--virtual-panel-id", str(virtual_panel_id)])
    further_args.extend(lims_ids)
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-coverage-data",
        output_to_file,
        output_indent,
        further_args,
    )

    if expect_success:
        expected_output = {}
        for lims_id in lims_ids:
            n_items = random.randint(1, 10)
            data = [CoverageDataFactory.build().model_dump(mode="json") for _ in range(n_items)]
            expected_output[lims_id] = data

            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/{lims_id}/coverage",
                json=data,
            )
    else:
        expected_output = None
        for lims_id in lims_ids:
            varvis_mockapi_with_login.get(MOCK_URL + f"api/{lims_id}/coverage", status_code=400)

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "analysis_ids, output_to_file, output_indent",
    [
        (None, False, None),
        ([2, 3], False, None),
        (None, True, 2),
    ],
)
def test_get_analyses(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    analysis_ids,
    output_to_file,
    output_indent,
):
    further_args = []
    if analysis_ids is not None:
        further_args.extend(["--analysis-ids"] + list(map(str, analysis_ids)))

    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-analyses",
        output_to_file,
        output_indent,
        further_args,
    )

    expected_output = []
    if analysis_ids is None:
        ids = list(range(1, 10))
    else:
        ids = analysis_ids
    mock_data = []
    for id_ in ids:
        model_instance = AnalysisItemFactory.build(id=id_).model_dump(mode="json")
        mock_data.append(model_instance)
        expected_output.append(model_instance)

    varvis_mockapi_with_login.get(
        MOCK_URL + "api/analyses",
        json={"response": mock_data, "success": True},
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "simulate_output_size, output_to_file, output_indent",
    [
        (0, False, None),
        (5, False, None),
        (10, True, 2),
    ],
)
def test_get_report_info_for_persons(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    simulate_output_size,
    output_to_file,
    output_indent,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-report-info-for-persons",
        output_to_file,
        output_indent,
    )

    expected_output = []
    mock_data = []
    for i in range(1, simulate_output_size + 1):
        model_instance = PersonReportItemFactory.build(limsId=f"mock-person-{i}").model_dump(mode="json")
        mock_data.append(model_instance)
        expected_output.append(model_instance)

    varvis_mockapi_with_login.get(
        MOCK_URL + "api/cases/reports/info",
        json={"response": mock_data, "success": True},
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output or None)


@pytest.mark.parametrize(
    "lims_ids, expect_error, output_to_file, output_indent",
    [
        (["NON_EXISTENT"], True, None, None),
        (["P2-NA12878"], False, False, None),
        (["P2-NA12878", "P1-NA12878"], False, False, None),
        (["P2-NA12878", "NON_EXISTENT", "P1-NA12878"], False, True, 2),
    ],
)
def test_get_person_analyses(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_ids,
    expect_error,
    output_to_file,
    output_indent,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-person-analyses",
        output_to_file,
        output_indent,
        lims_ids,
    )

    expected_output = {}
    for lims_id in lims_ids:
        if lims_id == "NON_EXISTENT":
            varvis_mockapi_with_login.get(MOCK_URL + f"person/{lims_id}/analyses", status_code=400)
        else:
            mock_data = []
            for _ in range(random.randint(0, 4)):
                model_instance = AnalysisItemFactory.build(personLimsId=lims_id).model_dump(mode="json")
                mock_data.append(model_instance)
            expected_output[lims_id] = mock_data

            varvis_mockapi_with_login.get(
                MOCK_URL + f"person/{lims_id}/analyses",
                json=mock_data,
            )

    if expect_error:
        expected_output = None

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "lims_ids, draft, inactive, expect_error, output_to_file, output_indent",
    [
        (["NON_EXISTENT"], False, False, True, None, None),
        (["P2-NA12878"], False, False, False, False, None),
        (["P2-NA12878", "P1-NA12878"], False, False, False, False, None),
        (["P2-NA12878", "NON_EXISTENT", "P1-NA12878"], False, False, False, True, 2),
        (["P2-NA12878", "P3-DRAFT", "P1-NA12878"], True, True, False, False, 2),
    ],
)
def test_get_case_report(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_ids,
    draft,
    inactive,
    expect_error,
    output_to_file,
    output_indent,
):
    further_args = lims_ids.copy()
    if draft:
        further_args.append("--draft")
    if inactive:
        further_args.append("--inactive")

    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-case-report",
        output_to_file,
        output_indent,
        further_args,
    )

    expected_output = {}
    for lims_id in lims_ids:
        if lims_id == "NON_EXISTENT":
            varvis_mockapi_with_login.get(MOCK_URL + f"api/cases/{lims_id}/report", status_code=404)
        else:
            mock_data = CaseReportFactory.build(draft=lims_id.endswith("DRAFT")).model_dump(mode="json")
            expected_output[lims_id] = mock_data

            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/cases/{lims_id}/report",
                json={"response": mock_data, "success": True},
            )

    if expect_error:
        expected_output = None

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "lims_ids, output_to_file, output_indent, expect_error",
    [
        (["P1-NA12878", "200000000"], False, None, False),
        (["OCI3-QK333-Zelllinie-dx-twist", "NON_EXISTENT"], True, 1, False),
        (["NON_EXISTENT"], False, None, True),
    ],
)
def test_get_person(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    lims_ids,
    output_to_file,
    output_indent,
    expect_error,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-person",
        output_to_file,
        output_indent,
        lims_ids,
    )

    expected_output = {}
    for lims_id in lims_ids:
        if lims_id == "NON_EXISTENT":
            varvis_mockapi_with_login.get(MOCK_URL + f"api/person/{lims_id}", status_code=404)
        else:
            mock_data = PersonDataFactory.build().model_dump(mode="json")
            mock_data["personalInformation"]["limsId"] = lims_id
            mock_data["clinicalInformation"]["limsId"] = lims_id
            expected_output[lims_id] = mock_data

            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/person/{lims_id}",
                json={"response": mock_data, "success": True},
            )

    if expect_error:
        expected_output = None

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "set_data, input_from_file, expect_error",
    [
        ({}, None, None),
        ({}, "-", None),
        ({}, "test.json", None),
        (
            {"birthDateDay": "123"},
            None,
            "The provided birth date '1234-12-123' is not in the expected format YYYY-MM-DD",
        ),
        (
            {"id": None},
            None,
            "The LIMS ID must be provided when passing person data via CLI arguments",
        ),
        (
            {"id": None},
            "test2.json",
            "The provided JSON data is not valid",
        ),
    ],
)
def test_create_or_update_person(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    set_data,
    input_from_file,
    expect_error,
):
    person_fields_to_args = {
        "id": "lims-id",
        "familyId": "family-id",
        "firstName": "first-name",
        "lastName": "last-name",
        "comment": "comment",
        "sex": "sex",
        "country": "country",
        "birthDate": "birth-date",
        "hpoTermIds": "hpo-term-ids",
    }

    person_data = PersonUpdateDataFactory.build(birthDateYear=1234, birthDateMonth=12, birthDateDay=9).model_dump()
    person_data.update(set_data)

    further_args = []
    if input_from_file is None:
        # data provided via args
        for fieldname, argname in person_fields_to_args.items():
            val = None
            if fieldname == "birthDate":
                val = (
                    str(person_data["birthDateYear"])
                    + "-"
                    + str(person_data["birthDateMonth"])
                    + "-"
                    + str(person_data["birthDateDay"])
                )
            elif fieldname == "hpoTermIds":  #  pragma: no cover
                if person_data[fieldname]:
                    val = " ".join(person_data[fieldname])
            else:
                if person_data[fieldname]:
                    val = str(person_data[fieldname])
            if val is not None:
                further_args.extend([f"--{argname}", val])

    _set_up_cmd_args_and_env_with_input(
        monkeypatch,
        tmp_path,
        "create-or-update-person",
        input_from_file,
        further_args,
        person_data,
    )

    def mock_response_callback(_, context):
        context.status_code = 200
        return b"123"

    varvis_mockapi_with_login.put(
        MOCK_URL + "api/person",
        content=mock_response_callback,
    )

    if expect_error:
        with pytest.raises(SystemExit) as e:
            main()
        assert e.value.code != 0
        captured = capfd.readouterr()
        assert expect_error in captured.err
    else:
        main()
        captured = capfd.readouterr()
        assert captured.out.startswith("Running varvis_connector ")
        assert "Successfully created or updated person with internal person ID 123" in captured.out
        assert "Logout successful" in captured.out


@pytest.mark.parametrize(
    "filename, output_to_file, output_indent, expect_error",
    [
        (["string1"], False, None, None),
        (["string1", "string2"], False, 2, None),
        (["string1", "string2"], True, 0, None),
        (["NON_EXISTENT"], False, None, True),
    ],
)
def test_find_analyses_by_filename(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    filename,
    output_to_file,
    output_indent,
    expect_error,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "find-analyses-by-filename",
        output_to_file,
        output_indent,
        filename,
    )

    if expect_error:
        expected_output = None
    else:
        expected_output = []
        for _ in range(random.randint(1, 5)):
            mock_data = FindByInputFileNameAnalysisItemFactory.build(
                matchingCustomerProvidedInputFilePath="/".join(filename)
            ).model_dump(mode="json")
            expected_output.append(mock_data)

    varvis_mockapi_with_login.get(
        MOCK_URL + "analysis-list/find-by-customer-provided-input-file-name",
        json={"response": expected_output or [], "success": True},
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "simulate_n_vp, simulate_n_fail, output_to_file, output_indent",
    [
        (1, 0, False, None),
        (5, 1, True, 2),
        (3, 3, False, 2),
    ],
)
def test_get_virtual_panel(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    simulate_n_vp,
    simulate_n_fail,
    output_to_file,
    output_indent,
):
    expected_output = {}
    vp_ids_args = []
    for i in range(simulate_n_vp):
        vp_id = i + 1
        vp_id_str = str(vp_id)
        vp_ids_args.append(vp_id_str)

        if i < simulate_n_fail:
            varvis_mockapi_with_login.get(
                MOCK_URL + f"virtual-panel/{vp_id}",
                json={
                    "response": None,
                    "success": True,
                },  # this is what the crazy varvis API does
            )
        else:
            vp_data = VirtualPanelDataFactory.build(id=vp_id).model_dump(mode="json")
            expected_output[vp_id_str] = vp_data
            varvis_mockapi_with_login.get(
                MOCK_URL + f"virtual-panel/{vp_id}",
                json={"response": vp_data, "success": True},
            )

    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-virtual-panel",
        output_to_file,
        output_indent,
        vp_ids_args,
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output or None)


@pytest.mark.parametrize(
    "set_data, input_from_file, expect_error",
    [
        ({"active": True}, None, None),
        ({"active": False}, None, None),
        ({}, "-", None),
        ({}, "test.json", None),
        (
            {"geneIds": []},
            None,
            "The provided data is not valid",
        ),
    ],
)
def test_create_virtual_panel(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    set_data,
    input_from_file,
    expect_error,
):
    """Create panels through arguments or JSON with explicit active and inactive argument cases."""
    # map model fields to command-line options
    virtual_panel_fields_to_args = {
        "name": "name",
        "active": "active",
        "geneIds": "gene-ids",
        "description": "description",
        "personId": "person-id",
    }

    vp_data = VirtualPanelUpdateDataFactory.build(
        geneIds=[random.randint(1, 100) for _ in range(random.randint(1, 10))]
    ).model_dump()
    vp_data.update(set_data)
    del vp_data["id"]  # must not be set when creating VP

    further_args = []
    if input_from_file is None:
        # data provided via args
        for fieldname, argname in virtual_panel_fields_to_args.items():
            val = None
            if fieldname == "geneIds":
                if vp_data[fieldname]:
                    val = list(map(str, vp_data[fieldname]))
            else:
                if vp_data[fieldname]:
                    val = str(vp_data[fieldname])
            if val is not None:
                if fieldname == "active":
                    further_args.append(f"--{argname}")
                elif isinstance(val, list):
                    further_args.extend([f"--{argname}"] + val)
                else:
                    further_args.extend([f"--{argname}", val])

    _set_up_cmd_args_and_env_with_input(
        monkeypatch,
        tmp_path,
        "create-virtual-panel",
        input_from_file,
        further_args,
        vp_data,
    )

    def mock_response_callback(_, context):
        context.status_code = 200
        return {"response": 123, "success": True}

    varvis_mockapi_with_login.post(
        MOCK_URL + "api/virtual-panel",
        json=mock_response_callback,
    )

    if expect_error:
        with pytest.raises(SystemExit) as e:
            main()
        assert e.value.code != 0
        captured = capfd.readouterr()
        assert expect_error in captured.err
    else:
        main()
        captured = capfd.readouterr()
        assert captured.out.startswith("Running varvis_connector ")
        assert "Successfully created virtual panel with ID 123" in captured.out
        assert "Logout successful" in captured.out


@pytest.mark.parametrize(
    "set_data, input_from_file, expect_error",
    [
        ({}, None, None),
        ({}, "-", None),
        ({}, "test.json", None),
        (
            {"id": None},
            None,
            "When updating a virtual panel, an ID must be given",
        ),
        (
            {"id": 999},
            None,
            "Could not retrieve existing virtual panel data for ID 999",
        ),
    ],
)
def test_update_virtual_panel(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    set_data,
    input_from_file,
    expect_error,
):
    virtual_panel_fields_to_args = {
        "id": "id",
        "name": "name",
        "active": "active",
        "geneIds": "gene-ids",
        "description": "description",
        "personId": "person-id",
    }

    vp_data = VirtualPanelUpdateDataFactory.build(
        id=123, geneIds=[random.randint(1, 100) for _ in range(random.randint(1, 10))]
    ).model_dump()
    vp_data.update(set_data)

    further_args = []
    if input_from_file is None:
        # data provided via args
        for fieldname, argname in virtual_panel_fields_to_args.items():
            val = None
            if fieldname == "geneIds":
                if vp_data[fieldname]:
                    val = list(map(str, vp_data[fieldname]))
            elif fieldname == "active":  # pragma: no cover
                if vp_data[fieldname]:
                    further_args.append("--active")
                else:
                    further_args.append("--inactive")
            else:
                if vp_data[fieldname]:
                    val = str(vp_data[fieldname])

            if val is not None and fieldname != "active":
                if isinstance(val, list):
                    further_args.extend([f"--{argname}"] + val)
                else:
                    further_args.extend([f"--{argname}", val])

    _set_up_cmd_args_and_env_with_input(
        monkeypatch,
        tmp_path,
        "update-virtual-panel",
        input_from_file,
        further_args,
        vp_data,
    )

    def mock_response_callback(_, context):
        context.status_code = 200
        return {"response": 123, "success": True}

    existing_vp_data = VirtualPanelDataFactory.build(id=123).model_dump(mode="json")
    varvis_mockapi_with_login.get(
        MOCK_URL + "virtual-panel/123",
        json={"response": existing_vp_data, "success": True},
    )
    varvis_mockapi_with_login.get(
        MOCK_URL + "virtual-panel/999",
        json={
            "response": None,
            "success": True,
        },  # crazy, but this is actually what the Varvis API does
    )

    varvis_mockapi_with_login.post(
        MOCK_URL + "api/virtual-panel",
        json=mock_response_callback,
    )

    if expect_error:
        with pytest.raises(SystemExit) as e:
            main()
        assert e.value.code != 0
        captured = capfd.readouterr()
        assert expect_error in captured.err
    else:
        main()
        captured = capfd.readouterr()
        assert captured.out.startswith("Running varvis_connector ")
        assert "Successfully updated virtual panel with ID 123" in captured.out
        assert "Logout successful" in captured.out


@pytest.mark.parametrize(
    "simulate_n_summaries, output_to_file, output_indent",
    [
        (1, False, None),
        (5, False, None),
        (3, True, 2),
        (0, True, 2),
    ],
)
def test_get_virtual_panel_summaries(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    simulate_n_summaries,
    output_to_file,
    output_indent,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-virtual-panel-summaries",
        output_to_file,
        output_indent,
    )

    expected_output = []
    for _ in range(simulate_n_summaries):
        model_instance = VirtualPanelSummaryFactory.build().model_dump(mode="json")
        expected_output.append(model_instance)

    varvis_mockapi_with_login.get(
        MOCK_URL + "virtual-panels",
        json={"response": expected_output, "success": True},
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "simulate_n_genes, output_to_file, output_indent",
    [
        (1, False, None),
        (5, False, None),
        (3, True, 2),
        (0, True, 2),
    ],
)
def test_get_all_genes(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    simulate_n_genes,
    output_to_file,
    output_indent,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-all-genes",
        output_to_file,
        output_indent,
    )

    expected_output = []
    for _ in range(simulate_n_genes):
        model_instance = VarvisGeneFactory.build().model_dump(mode="json")
        expected_output.append(model_instance)

    varvis_mockapi_with_login.get(
        MOCK_URL + "virtual-panel-genes",
        json={"response": expected_output, "success": True},
    )

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "analysis_ids, expect_success, output_to_file, output_indent",
    [
        ([1], True, False, None),
        ([1, 0, 2], True, False, 2),
        ([1, 2, 2], True, True, 2),
        ([0], False, False, None),
    ],
)
def test_get_file_download_links(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    analysis_ids,
    expect_success,
    output_to_file,
    output_indent,
):
    _, output_file = _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "get-file-download-links",
        output_to_file,
        output_indent,
        list(map(str, analysis_ids)),
    )

    expected_output = {}
    for id_ in analysis_ids:
        if id_ <= 0:
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/analysis/{id_}/get-file-download-links",
                status_code=400,
            )
        else:
            model_instance = AnalysisFileDownloadLinksFactory.build(id=id_).model_dump(mode="json")
            expected_output[str(id_)] = model_instance
            varvis_mockapi_with_login.get(
                MOCK_URL + f"api/analysis/{id_}/get-file-download-links",
                json={"response": model_instance, "success": True},
            )

    if not expect_success:
        expected_output = None

    _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output)


@pytest.mark.parametrize(
    "analysis_ids, output_dir_given, create_folder_per_id, file_pattern, overwrite, simulate_file_exists, no_progress, parallel_downloads",
    [
        ([1], False, False, None, False, False, False, None),
        ([0, 1], False, False, None, False, False, False, None),
        ([0, 1, 2], True, False, None, False, False, False, None),
        ([0, 1, 2], True, True, None, False, False, False, None),
        ([0, 1, 2], False, True, None, False, False, False, None),
        ([0, 1, 2], True, "an_%ID", None, False, False, False, None),
        ([1], False, False, ["*.gz"], False, False, False, None),
        ([1], False, False, ["*.gz", "*.bai"], False, False, False, None),
        ([1], False, False, None, False, True, False, None),
        ([1], False, False, None, True, True, False, None),
        ([1], False, False, None, False, False, True, None),
        ([0, 1, 2], True, "an_%ID", None, False, False, False, 2),
        ([0, 1, 2], True, "ana", None, False, False, True, 10),
    ],
)
def test_download_files(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    analysis_ids,
    output_dir_given,
    create_folder_per_id,
    file_pattern,
    overwrite,
    simulate_file_exists,
    no_progress,
    parallel_downloads,
):
    if output_dir_given:
        output_dir = tmp_path / "downloads"
        output_dir.mkdir()
    else:
        monkeypatch.chdir(tmp_path)
        output_dir = tmp_path

    mocked_files_per_id = {}
    for a_id in analysis_ids:
        mocked_files = create_varvis_mockapi_downloads(
            varvis_mockapi_with_login,
            a_id,
            a_id < 1,
            simulate_file_exists,
            output_dir,
            fname_prepend=f"{a_id}_",
        )
        mocked_files_per_id[a_id] = mocked_files

    further_args = list(map(str, analysis_ids))
    if output_dir_given:
        further_args.extend(["--output-dir", str(output_dir)])
    if create_folder_per_id:
        if create_folder_per_id is True:
            further_args.append("--create-folder-per-id")
        else:
            further_args.extend(["--create-folder-per-id", create_folder_per_id])
    if file_pattern:
        for pat in file_pattern:
            further_args.extend(["--file-pattern", pat])
    if overwrite:
        further_args.append("--overwrite")
    if no_progress:
        further_args.append("--no-progress")
    if parallel_downloads:
        further_args.extend(["--parallel-downloads", str(parallel_downloads)])

    _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "download-files",
        False,
        None,
        further_args,
    )
    monkeypatch.setenv("TEST_WRITES_TO_STDOUT", "0")

    main()

    captured = capfd.readouterr()
    assert captured.out.startswith("Running varvis_connector ")

    dl_index = 1
    for a_id, mocked_files in mocked_files_per_id.items():
        if create_folder_per_id is True:
            target_folder = output_dir / str(a_id)
        elif isinstance(create_folder_per_id, str):
            if "%ID" in create_folder_per_id:
                target_folder = output_dir / create_folder_per_id.replace("%ID", str(a_id))
            else:
                target_folder = output_dir / (create_folder_per_id + str(a_id))
        else:
            target_folder = output_dir

        assert target_folder.exists()

        for f in mocked_files:
            if f == ".":
                continue

            f_path = target_folder / f
            f_exists = f_path.is_file()
            if a_id == 0:
                assert not f_exists
            else:
                if f.endswith(".archive") or f == " ":
                    assert not f_exists
                else:
                    if file_pattern:
                        f_lwr = f.lower()
                        assert f_exists == any(fnmatchcase(f_lwr, pat.lower()) for pat in file_pattern)
                    else:
                        assert f_exists

            if f_exists:
                overwritten = False
                if simulate_file_exists and f == mocked_files[0] and not overwrite:
                    assert f_path.read_text() == "already existed"
                else:
                    assert f_path.read_text() == "testdata"
                    overwritten = simulate_file_exists and (f == mocked_files[0]) and overwrite

                assert f"Download #{dl_index}: " in captured.out
                assert (f"Download #{dl_index}: 0.00B" in captured.out) == (no_progress is False or overwritten is True)

                if not (simulate_file_exists or overwrite or f != mocked_files[0]):
                    dl_index += 1


def test_download_files_rejects_folder_template_outside_output_dir(
    capfd, monkeypatch, tmp_path, varvis_mockapi_with_login
):
    output_dir = tmp_path / "downloads"
    output_dir.mkdir()
    _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "download-files",
        False,
        None,
        ["1", "--output-dir", str(output_dir), "--create-folder-per-id", "../escaped-%ID"],
    )

    main()

    assert not (tmp_path / "escaped-1").exists()
    assert "escapes the output directory" in capfd.readouterr().err


def test_download_files_rejects_target_path_collision(capfd, monkeypatch, tmp_path, varvis_mockapi_with_login):
    """Reject batch downloads when distinct URLs would write to the same file."""
    # serve the same filename from different analysis-specific URLs
    for analysis_id in (1, 2):
        varvis_mockapi_with_login.get(
            f"{MOCK_URL}api/analysis/{analysis_id}/get-file-download-links",
            json={
                "success": True,
                "response": {
                    "id": analysis_id,
                    "customerProvidedInputFilePaths": [],
                    "apiFileLinks": [
                        {
                            "fileName": "alignment.bam",
                            "downloadLink": f"https://mock-dl/{analysis_id}/alignment.bam",
                            "currentlyArchived": False,
                        }
                    ],
                },
            },
        )

    # request concurrent downloads into a shared output directory
    _set_up_cmd_args_and_env_with_output(
        tmp_path,
        monkeypatch,
        "download-files",
        False,
        None,
        ["1", "2", "--output-dir", str(tmp_path), "--parallel-downloads", "2", "--no-progress"],
    )
    with mock.patch.object(VarvisClient, "download_files_from_urls_parallel") as download_mock:
        with pytest.raises(SystemExit) as exc_info:
            main()

    # reject the batch before either URL can write the colliding file
    assert exc_info.value.code == 1
    download_mock.assert_not_called()
    assert not (tmp_path / "alignment.bam").exists()
    err = capfd.readouterr().err
    assert "Download target path collision detected" in err
    assert "alignment.bam" in err


@pytest.mark.parametrize(
    "method, endpoint, raw_input, input_data, input_from_file, output_to_file, output_indent, simulate_error",
    [
        (None, "mockapi/test1", False, None, None, False, None, False),
        ("get", "/mockapi/test2", False, None, None, False, None, False),
        ("get", "/mockapi/test2", False, None, None, False, None, True),
        ("post", "api/mockapi/test3", False, {"x": 1}, "-", False, None, False),
        ("put", "mockapi/test4", True, {"x": 1}, "test.json", False, 2, False),
        ("head", "mockapi/test5", True, None, None, True, 1, False),
        ("patch", "mockapi/test6", False, None, None, False, None, False),
        ("delete", "mockapi/test7", False, None, None, False, None, False),
    ],
)
def test_request(
    capfd,
    monkeypatch,
    tmp_path,
    varvis_mockapi_with_login,
    method,
    endpoint,
    raw_input,
    input_data,
    input_from_file,
    output_to_file,
    output_indent,
    simulate_error,
):
    further_args = [endpoint]
    if method:
        further_args.append(f"--{method}")
    if raw_input:
        further_args.append("--raw-input")

    if output_to_file:
        output_file = tmp_path / "output.json"
        further_args.extend(["--output", str(output_file)])
        monkeypatch.setenv("TEST_WRITES_TO_STDOUT", "0")
    else:
        output_file = None
        monkeypatch.setenv("TEST_WRITES_TO_STDOUT", "1")

    if output_indent:
        further_args.extend(["--output-indent", str(output_indent)])

    _set_up_cmd_args_and_env_with_input(
        monkeypatch,
        tmp_path,
        "request",
        input_from_file,
        further_args,
        input_data,
        input_optional=True,
    )

    expected_output = {"response": 123, "success": not simulate_error}

    def mock_response_callback(_, context):
        context.status_code = 400 if simulate_error else 200
        return expected_output

    requests_mock_method = getattr(varvis_mockapi_with_login, method) if method else varvis_mockapi_with_login.get
    requests_mock_method(
        MOCK_URL + endpoint.removeprefix("/"),
        json=mock_response_callback,
    )

    if simulate_error:
        with pytest.raises(SystemExit) as e:
            main()
        assert e.value.code != 0

        out, err = capfd.readouterr()

        if not output_to_file:
            err, out = out, err

        assert "Varvis API returned HTTP status code 400" in out
    else:
        main()
        out, err = capfd.readouterr()

        if not output_to_file:
            err, out = out, err

        assert out.startswith("Running varvis_connector ")

        if input_data is not None:
            if raw_input:
                assert "Sending raw input data" in out
            else:
                assert "Sending JSON input data" in out

        if output_file:
            output_text = output_file.read_text()
        else:
            output_text = err.strip()

        assert json.loads(output_text) == expected_output
        assert output_text == json.dumps(expected_output, indent=output_indent or None)

    assert "Logout successful" in out


@pytest.mark.parametrize(
    "cmd, further_args, endpoint, expected_query",
    [
        (
            "get-snv-annotations",
            ["--region", "chr1:1-2", "--region", "2:3-4", "5"],
            "api/analysis/5/annotations",
            "region=chr1:1-2&region=2:3-4",
        ),
        (
            "get-snv-annotations",
            ["--stream", "--virtual-panel-id", "7", "5"],
            "api/analysis/5/annotations",
            "virtualPanelId=7",
        ),
        (
            "get-cnv-target-results",
            ["L1", "5", "--region", "chr1:1-2"],
            "api/results/L1/cnv",
            "analysisIds=5&region=chr1:1-2",
        ),
    ],
)
def test_result_filter_options(
    capfd, monkeypatch, tmp_path, varvis_mockapi_with_login, cmd, further_args, endpoint, expected_query
):
    """Forward --virtual-panel-id and repeated --region options as server-side filters."""
    _set_up_cmd_args_and_env_with_output(tmp_path, monkeypatch, cmd, False, None, further_args)
    varvis_mockapi_with_login.get(MOCK_URL + endpoint, status_code=404)

    with pytest.raises(SystemExit):
        main()

    queries = [urlsplit(r.url).query for r in varvis_mockapi_with_login.request_history if endpoint in r.url]
    assert queries == [expected_query]


@pytest.mark.parametrize(
    "cmd, further_args, expected_err",
    [
        ("get-snv-annotations", ["--virtual-panel-id", "7", "--region", "chr1:1-2", "5"], "not allowed with argument"),
        ("get-cnv-target-results", ["L1", "5", "--virtual-panel-id", "7", "--region", "chr1:1-2"], "not allowed with"),
        ("get-snv-annotations", ["--region", "chr1:5-1", "5"], 'Invalid region "chr1:5-1"'),
        ("get-cnv-target-results", ["L1", "5", "--region", "chr1"], 'Invalid region "chr1"'),
    ],
)
def test_result_filter_options_invalid(capfd, monkeypatch, tmp_path, cmd, further_args, expected_err):
    """Reject malformed regions and regions combined with a virtual panel before contacting varvis."""
    _set_up_cmd_args_and_env_with_output(tmp_path, monkeypatch, cmd, False, None, further_args)

    with pytest.raises(SystemExit) as exc_info:
        main()

    assert exc_info.value.code == 2
    assert expected_err in capfd.readouterr().err


def _set_up_cmd_args_and_env_with_output(tmp_path, monkeypatch, cmd, output_to_file, output_indent, further_args=None):
    connection_args = [
        "--api-url",
        MOCK_URL,
        "--username",
        "mockuser",
        "--password",
        "mockpw",
    ]

    cmd_args = []

    if output_to_file:
        output_file = tmp_path / "output.json"
        cmd_args.extend(["--output", str(output_file)])
        monkeypatch.setenv("TEST_WRITES_TO_STDOUT", "0")
    else:
        output_file = None
        monkeypatch.setenv("TEST_WRITES_TO_STDOUT", "1")

    if output_indent:
        cmd_args.extend(["--output-indent", str(output_indent)])

    if further_args:
        cmd_args.extend(further_args)

    monkeypatch.setattr(
        sys,
        "argv",
        ["varvis_connector"] + connection_args + [cmd] + cmd_args,
    )

    return cmd_args, output_file


def _set_up_cmd_args_and_env_with_input(
    monkeypatch,
    tmp_path,
    cmd,
    input_from_file,
    further_args,
    data,
    input_optional=False,
):
    if input_from_file is not None:
        # data provided via stdin
        if input_from_file == "-":
            monkeypatch.setattr("sys.stdin", StringIO(json.dumps(data)))
        else:
            # data provided via file
            input_from_file = tmp_path / input_from_file
            with input_from_file.open("w") as f:
                json.dump(data, f)

    connection_args = [
        "--api-url",
        MOCK_URL,
        "--username",
        "mockuser",
        "--password",
        "mockpw",
    ]

    cmd_args = []

    if input_from_file and (input_optional or input_from_file != "-"):
        cmd_args.extend(["--input", str(input_from_file)])

    if further_args:
        cmd_args.extend(further_args)

    monkeypatch.setattr(
        sys,
        "argv",
        ["varvis_connector"] + connection_args + [cmd] + cmd_args,
    )

    return cmd_args


def _run_cmd_and_check_output(capfd, output_file, output_indent, expected_output, expected_err_msg=None):
    if expected_output is None:
        with pytest.raises(SystemExit):
            main()

        captured = capfd.readouterr()
        expected_err_msg = expected_err_msg or "Data retrieval failed for all requests. No data to write."
        assert expected_err_msg in captured.err
    else:
        main()

        captured = capfd.readouterr()

        if output_file:
            assert captured.out.startswith("Running varvis_connector ")
            output_text = output_file.read_text()
        else:
            assert captured.err.startswith("Running varvis_connector ")
            output_text = captured.out.strip()

        assert json.loads(output_text) == expected_output
        assert output_text == json.dumps(expected_output, indent=output_indent or None)
