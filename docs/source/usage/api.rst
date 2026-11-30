Python API
==========

The ``varvis-connector`` package provides a typed Python API for interacting with the Varvis API through
``VarvisClient``. It supports low-memory SNV iteration with optional temporary-file caching, safe parallel downloads
with connection pooling, and coordinated session recovery for concurrent requests. Separate connection and read
timeouts and configurable retry settings let you tune the client for large responses and automated workflows.

Basic Usage
-----------

To use the Python API, you first need to import the ``VarvisClient`` class:

.. code-block:: python

    from varvis_connector import VarvisClient

Then, you can create an instance of the client and authenticate:

.. code-block:: python

    # Create a client instance
    client = VarvisClient(
        api_url="https://varvis.example.com/",
        username="your_username",
        password="your_password"
    )

    # Authenticate with the Varvis API
    client.login()

Alternatively, you can initialize the client using environment variables:

.. code-block:: python

    # Initialize from environment variables
    client = VarvisClient.from_env()

    # Authenticate with the Varvis API
    client.login()

This requires the following environment variables to be set:

* ``VARVIS_URL``: The base URL for the Varvis API
* ``VARVIS_USER``: Your Varvis username (a dedicated API user since varvis 2.12.0, see :ref:`API users <api_user>`)
* ``VARVIS_PASSWORD``: Your Varvis password

See the :doc:`../installation` section for all environment variables that can be set.

Client Initialization Options
-----------------------------

The ``VarvisClient`` constructor accepts the following parameters:

* ``api_url`` (str): The base URL for the Varvis API. Must end with a slash ``/``, or one will be added automatically.
* ``username`` (str): The username for Varvis authentication.
* ``password`` (str): The password for Varvis authentication.
* ``https_proxy`` (str, optional): HTTPS proxy to use.
* ``ssl_verify`` (bool, optional): Whether to verify SSL certificates. Default is ``True``.
* ``connection_timeout`` (float, optional): Legacy HTTP timeout in seconds for both connection and response reads. Default is 10 seconds.
* ``connect_timeout`` (float, optional): Connection timeout in seconds. When set with or without ``read_timeout``, phase-specific timeouts are used.
* ``read_timeout`` (float, optional): Response-read timeout in seconds. When set with or without ``connect_timeout``, phase-specific timeouts are used.
* ``backoff_factor_seconds`` (float, optional): Backoff factor for API request and session recovery retries in seconds. Default is 0.5 seconds. Request retry delays use full jitter, chosen uniformly between zero and ``backoff_factor_seconds * 2 ** (retry_number - 1)``; zero disables delays. Shared session recovery uses deterministic exponential backoff.
* ``backoff_max_tries`` (int, optional): Maximum attempts per API request and per shared session recovery. Default is 5.
* ``download_chunk_size`` (int, optional): Bytes read per file-download chunk. Default is 5242880 (5 MiB). SNV streaming has its own ``chunk_size`` argument.
* ``download_pool_size`` (int, optional): Number of cached download connection pools. Default is 0, which uses the parallel download worker count.
* ``download_pool_max_size`` (int, optional): Maximum connections retained per download pool. Default is 0, which uses the parallel download worker count.
* ``download_backoff_factor_seconds`` (float, optional): Independent backoff factor for download retries with full jitter. Default is 0.5 seconds; zero disables delays.
* ``download_max_retries`` (int, optional): Maximum HTTP adapter retries per download request. Default is 2, allowing three attempts in total. Before each retry, the delay is chosen uniformly between zero and ``download_backoff_factor_seconds * 2 ** (retry_number - 1)``. Failures while streaming the response body are not retried.
* ``logger`` (logging.Logger, optional): Logger instance to use instead of default logger.

Authentication
--------------

Before making any API calls, you must authenticate:

.. code-block:: python

    client.login()

The client will automatically handle session management, including refreshing the authentication token when needed.

Concurrent requests using an invalidated session share one recovery sequence. One worker
performs up to ``backoff_max_tries`` re-login attempts in total while the others wait for
the result. This login budget is separate from each request's HTTP attempt budget and
does not include the initial explicit login. All affected workers receive the recovered
session or the recovery failure, including workers whose responses arrive late. A later
API request can start a fresh recovery sequence after a failed one. Requests with
``allow_retries=False`` do not initiate automatic recovery.

To explicitly log out and end the session:

.. code-block:: python

    client.logout()

Explicit logout invalidates existing recovery work, including when authentication has
already been cleared during recovery backoff. Waiting workers receive a ``VarvisError``;
old workers cannot start another login attempt or retry through a later session.
A login already in progress finishes before logout proceeds. HTTP requests already in
flight are not interrupted. Call ``client.login()`` explicitly to authenticate again.

VarvisClient API
----------------

The :doc:`API documentation </api/client>` gives an overview about all available methods.

Streaming SNV Annotations
-------------------------

For large whole-exome sequencing (WES) or whole-genome sequencing (WGS) analyses, loading the complete SNV annotations eagerly into memory using :meth:`~varvis_connector.VarvisClient.get_snv_annotations` can consume hundreds of megabytes or gigabytes of RAM.

Choose a streaming mode according to when the header is available and where the response should be stored:

.. list-table:: SNV streaming modes
   :header-rows: 1
   :widths: 25 35 40

   * - Mode
     - Storage
     - First row available
   * - Default raw lists
     - Incremental parser buffers
     - During the HTTP transfer
   * - Supplied ``header``
     - Incremental parser buffers
     - During the HTTP transfer; supports dictionaries and filters
   * - ``allow_buffering=True`` without a header
     - All rows in RAM
     - After the trailing header is parsed
   * - ``stream_to_tempfile=True``
     - Full response in a temporary file
     - After the transfer and header scan; supports dictionaries and filters

Varvis normally sends ``data`` before ``header``. Dictionary output and filtering require
a supplied header, row buffering, or temporary-file caching. Fetching a header separately
and then iterating makes two HTTP requests; temporary-file mode uses one response.
Calling ``get_snv_annotation_header()`` alone can still transfer and scan almost the entire
payload when the header is last, although it discards rows as it reads them.

To stream SNV annotations incrementally:

.. code-block:: python

    # Stream variants row-by-row as raw lists (constant < 2 MB peak RSS)
    for variant in client.iter_snv_annotations(analysis_id=37813):
        print(variant)

    # Stream variants as dictionaries with zero buffering by providing the header up front
    header = client.get_snv_annotation_header(analysis_id=37813)
    for variant in client.iter_snv_annotations(analysis_id=37813, as_dict=True, header=header):
        print(variant["Gene"], variant["Chr"], variant["Pos"])

    # cache one response to discover the trailing header without buffering rows in RAM
    for variant in client.iter_snv_annotations(analysis_id=37813, as_dict=True, stream_to_tempfile=True):
        print(variant["Gene"], variant["Chr"], variant["Pos"])

    # Stream variants with column header discovered at stream end (compact row buffering)
    for variant in client.iter_snv_annotations(analysis_id=37813, as_dict=True, allow_buffering=True):
        print(variant["Gene"], variant["Chr"], variant["Pos"])

    # Stream with filtering by target genes or genomic coordinates
    for variant in client.iter_snv_annotations(
        analysis_id=37813,
        header=header,
        target_genes={"BRAF", "KRAS"},
        target_coordinates={("chr7", 140753336)},
    ):
        print("Filtered variant:", variant)

Temporary-file streaming stores each response under ``$XDG_CACHE_HOME/varvis-connector``,
or ``~/.cache/varvis-connector`` when ``XDG_CACHE_HOME`` is unset, empty, or relative.
User cache directories are usually disk-backed, unlike system temporary directories
that may use RAM. If the cache directory or file cannot be created, streaming logs a
warning and uses the system temporary directory. Filesystem backing is not checked.
Temporary files are removed when iteration finishes, fails, or the generator is closed.
Allow enough free storage for the full decoded HTTP response. Cache write failures propagate;
they do not trigger another download or a switch to another directory. A supplied ``header``
takes precedence over the cached header for row mapping. Temporary-file mode resolves the
header before yielding rows even when ``allow_buffering=True``, so it avoids row buffering.

Dictionary keys use each column's ``id``, falling back to ``title`` and then ``col_<index>``.
Gene filters ignore case; coordinate filters accept chromosome names with or without ``chr``
and use 1-based positions. When both filters are supplied, a row must match both.
Scalar cells and array-valued annotations are supported. Gene IDs in arrays are translated
through the Gene column's ``dataDictionary``, and a match on any gene retains the row.
For dictionary-backed genes, supply full header descriptors rather than column names alone,
or let buffering or temporary-file mode discover them. Coordinate arrays use their first
chromosome and position values. Filtering preserves the original values in yielded rows.
Filters run locally and do not reduce the downloaded response size.

Since varvis 2.12.0, ``virtual_panel_id`` or ``regions`` restrict the rows on the server instead, which
reduces the downloaded response size. Both are available for :meth:`~varvis_connector.VarvisClient.get_snv_annotations`
and :meth:`~varvis_connector.VarvisClient.iter_snv_annotations`; ``regions`` is also available for
:meth:`~varvis_connector.VarvisClient.get_cnv_target_results`. Regions use the format ``<chromosome>:<start>-<end>``
with 1-based inclusive positions and cannot be combined with a virtual panel. Older varvis versions silently
ignore these filters: the annotation methods then return all rows, and ``get_cnv_target_results`` applies the
virtual panel last selected for the person instead, which can return no rows:

.. code-block:: python

    # only download variants in two regions
    for variant in client.iter_snv_annotations(37813, regions=["chr7:140719327-140924929", "chr12:25205246-25250936"]):
        print(variant)

If you stop iteration early, explicitly close the generator to release the HTTP response
and temporary file promptly. ``contextlib.closing`` handles this even when the loop exits early:

.. code-block:: python

    from contextlib import closing

    # close streaming resources after reading the first variant
    with closing(client.iter_snv_annotations(37813, as_dict=True, stream_to_tempfile=True)) as variants:
        for variant in variants:
            print(variant)
            break

``header_callback`` receives the response header when the row-parsing pass reaches it.
With a trailing header and no row buffering, this happens after the rows have been yielded;
closing the iterator early can prevent the callback from running.

Header Inspection
~~~~~~~~~~~~~~~~~

You can inspect or retrieve the SNV annotation header schema without loading all variant records:

.. code-block:: python

    header = client.get_snv_annotation_header(analysis_id=37813)
    for col in header:
        print(col.id, col.title)

Downloading Files
-----------------

Parallel downloads share a connection-pooled HTTP session for each batch, reusing connections
to the same host. By default, both the cached pool count and the connections retained per
pool use ``max_parallel_downloads``. Override these with ``download_pool_size`` and
``download_pool_max_size`` when constructing the client. The session closes after all
download workers finish.
These settings control connection reuse. They do not limit concurrent workers; use
``max_parallel_downloads`` to control concurrency. Download chunk sizes are controlled by
``download_chunk_size`` independently of SNV streaming.

Download request retries use a separate budget and backoff from API requests and session
recovery. With the defaults, a download request has up to three attempts, with random
delays of 0–0.5 seconds before the first retry and 0–1 second before the second.
``download_max_retries=0`` disables download retries, and
``download_backoff_factor_seconds=0`` disables their delays. Failures while streaming
the response body are cleaned up without restarting the download.

The :meth:`~varvis_connector.VarvisClient.download_files` method downloads each file to a temporary file beside its
destination and atomically replaces the destination only after the transfer completes. Failed or interrupted
downloads preserve existing destination files and remove their partial temporary files. When the server provides a
valid ``Content-Length`` for an uncompressed response, the client also verifies the downloaded byte count before
committing the file.

The lower-level :meth:`~varvis_connector.VarvisClient.download_files_from_urls_parallel` method rejects a batch before
starting workers if different URLs resolve to the same target path. Call
:meth:`~varvis_connector.VarvisClient.check_download_files_for_path_collisions` first when assembling download batches
from multiple sources and you need to report collisions yourself.

