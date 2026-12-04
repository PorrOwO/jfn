from console import Console
from runtime import Runtime
from .checksum import Checksum

type FunctionCatalogParams {
  functionCatalogLocation: string
  couchdbLocation: string
  couchdbUser: string
  couchdbPassword: string
  couchdbAuth[0,1]: string
  verbose: bool
}

// --- COUCHDB TYPES ---
type CouchDBError {
  error[0,1]: string
  reason[0,1]: string
}

type GetDocRequest {
  name: string
}

type DelDocRequest {
  name: string
  rev: string
}

type CouchDBGetResponse {
  "_id": string
  "_rev": string
  name[0,1]: string
  code: string
  checksum: string
}

type CouchDBCreateResponse {
  ok: bool
}

// All fields optional [0,1] so Jolie can parse BOTH success and error JSON from CouchDB without TypeMismatch
type CouchDBPutResponse {
  ok[0,1]: bool
  id[0,1]: string
  rev[0,1]: string
  error[0,1]: string
  reason[0,1]: string
}

// HTTP status codes are mapped to faults (see the outputPort below):
//   404 -> NotFound (getDoc, delDoc) / DbMissing (putDoc: the database does not exist)
//   409 -> Conflict, 412 -> DbExists, 401 -> Unauthorized
interface CouchDBInterface {
  RequestResponse:
    putDoc( undefined )( CouchDBPutResponse ) throws Conflict( CouchDBError ) DbMissing( CouchDBError ) Unauthorized( CouchDBError ),
    getDoc( GetDocRequest )( CouchDBGetResponse ) throws NotFound( CouchDBError ) Unauthorized( CouchDBError ),
    delDoc( DelDocRequest )( CouchDBPutResponse ) throws Conflict( CouchDBError ) NotFound( CouchDBError ) Unauthorized( CouchDBError ),
    createDb( void )( CouchDBCreateResponse ) throws DbExists( CouchDBError ) Unauthorized( CouchDBError )
}

// --- JFN CATALOG API ---
type FunctionCatalogRequest {
  name: string
  request_id[0,1]: string
}
type FunctionCatalogPutRequest {
  name: string
  code: string
  request_id[0,1]: string
  version[0,1]: string
}
type FunctionCatalogResult {
  error: bool
  data: string
}

// Contract shared by every caller (gateway, runner, singleton), identical to the etcd catalog.
// Faults declared here describe *catalog-level* conditions only, so callers do not depend on
// which store is behind the catalog.
interface FunctionCatalogAPI {
  RequestResponse:
    hash( FunctionCatalogRequest )( string ) throws FunctionNotFound( string ) BackendUnavailable( string ),
    get( FunctionCatalogRequest )( string ) throws FunctionNotFound( string ) BackendUnavailable( string ),
    put( FunctionCatalogPutRequest )( FunctionCatalogResult ),
    remove( FunctionCatalogRequest )( FunctionCatalogResult )
}

service FunctionCatalog(p : FunctionCatalogParams) {
  execution: concurrent
  embed Console as Console
  embed Runtime as Runtime
  embed Checksum as Checksum

  outputPort CouchDB {
    location: p.couchdbLocation
    protocol: http {
      format = "json"
      // Per-call diagnostic headers are out-of-band metadata: they are not
      // written into CouchDB documents and do not affect quorum behavior.
      requestHeaders -> backendRequestHeaders

      // "Basic base64(user:password)", computed in loader or passed in params
      addHeader.header[0] << "Authorization" {
        .value = "Basic " + p.couchdbAuth
      }

      osc.putDoc.template = "/jfn_functions/{name}"
      osc.putDoc.method = "put"
      osc.putDoc.statusCodes.Conflict = 409
      osc.putDoc.statusCodes.DbMissing = 404
      osc.putDoc.statusCodes.Unauthorized = 401

      osc.getDoc.template = "/jfn_functions/{name}"
      osc.getDoc.method = "get"
      osc.getDoc.statusCodes.NotFound = 404
      osc.getDoc.statusCodes.Unauthorized = 401

      // CouchDB needs the current revision to delete a document
      osc.delDoc.template = "/jfn_functions/{name}?rev={rev}"
      osc.delDoc.method = "delete"
      osc.delDoc.statusCodes.Conflict = 409
      osc.delDoc.statusCodes.NotFound = 404
      osc.delDoc.statusCodes.Unauthorized = 401

      osc.createDb.template = "/jfn_functions"
      osc.createDb.method = "put"
      osc.createDb.statusCodes.DbExists = 412
      osc.createDb.statusCodes.Unauthorized = 401
    }
    interfaces: CouchDBInterface
  }

  inputPort FunctionCatalogInput {
    location: p.functionCatalogLocation
    protocol: sodep
    interfaces: FunctionCatalogAPI
  }

  init {
    enableTimestamp@Console(true)()

    // Best effort: the database is also (re)created on demand by put, so a store that is
    // unreachable at startup does not leave the catalog permanently broken.
    scope( create_db ) {
      install(
        DbExists => {
          println@Console("CouchDB database 'jfn_functions' already exists.")()
        },
        Unauthorized => {
          println@Console("WARNING: CouchDB rejected the credentials (couchdbUser / couchdbPassword).")()
        },
        IOException => {
          println@Console("WARNING: could not reach CouchDB at startup: " + create_db.IOException)()
        },
        default => {
          println@Console("WARNING: could not create the CouchDB database (fault: " + create_db.default + ")")()
        }
      )
      createDb@CouchDB()( createRes )
      println@Console("Created CouchDB database 'jfn_functions'.")()
    }

    println@Console("Listening on " + p.functionCatalogLocation)()
  }

  main {
    [ put( request )( response ) {
      sha256@Checksum( request.code )( codeHash );
      // the code is stored base64-encoded inside the JSON document
      base64Encode@Checksum( request.code )( encodedCode );
      spanRequestID = "not_provided"
      spanVersion = "checksum:" + codeHash
      if ( is_defined( request.request_id ) ) {
        spanRequestID = request.request_id
      }
      if ( is_defined( request.version ) ) {
        spanVersion = request.version
      }

      // 1. read the current revision: CouchDB only accepts an overwrite that names it
      undef( docRev )
      storeFailed = false
      getStatus = "200"
      revisionText = "none"
      scope( check_exists ) {
        install(
          NotFound => {
            getStatus = "404"
            nullProcess   // a new function: there is no revision yet
          },
          Unauthorized => {
            getStatus = "401"
            storeFailed = true
            response.error = true
            response.data = "Function store rejected the credentials"
          },
          IOException => {
            getStatus = "transport_error"
            storeFailed = true
            response.error = true
            response.data = "Could not write to the function store: " + check_exists.IOException
          },
          Timeout => {
            getStatus = "timeout"
            storeFailed = true
            response.error = true
            response.data = "Timed out writing to the function store"
          },
          default => {
            getStatus = "backend_error"
            storeFailed = true
            response.error = true
            response.data = "Function store error (fault: " + check_exists.default + ")"
          }
        )
        println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
          " function=" + request.name + " version=" + spanVersion +
          " backend_member=" + p.couchdbLocation +
          " operation=GET purpose=upload_revision phase=start")()
        backendRequestHeaders.("X-JFN-Request-ID") = spanRequestID
        backendRequestHeaders.("X-JFN-Catalog-Operation") = "upload_revision"
        getDoc@CouchDB( { name = request.name } )( existingDoc )
        docRev = existingDoc.("_rev")
        if ( is_defined( docRev ) ) {
          revisionText = docRev
        }
      }
      println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
        " function=" + request.name + " version=" + spanVersion +
        " backend_member=" + p.couchdbLocation +
        " operation=GET purpose=upload_revision phase=end http_status=" + getStatus +
        " revision=" + revisionText)()

      // 2. write code and checksum in ONE document (a single atomic write, unlike the two keys of etcd)
      if ( !storeFailed ) {
        undef( putReq )
        putReq.name = request.name
        putReq.code = encodedCode
        putReq.checksum = codeHash
        if ( is_defined( docRev ) ) {
          putReq.("_rev") = docRev
        }

        // at most two attempts: if the database is missing, create it and write again
        attempt = 0
        written = false
        while ( !written && attempt < 2 ) {
          attempt++
          dbMissing = false
          putStatus = "pcap_pending"
          putRevision = "none"
          scope( write_doc ) {
            install(
              DbMissing => {
                putStatus = "404"
                dbMissing = true
                response.error = true
                response.data = "Function store database 'jfn_functions' does not exist"
              },
              Conflict => {
                putStatus = "409"
                response.error = true
                response.data = "Conflict writing to the function store (concurrent update of the same function)"
              },
              Unauthorized => {
                putStatus = "401"
                response.error = true
                response.data = "Function store rejected the credentials"
              },
              IOException => {
                putStatus = "transport_error"
                response.error = true
                response.data = "Could not write to the function store: " + write_doc.IOException
              },
              Timeout => {
                putStatus = "timeout"
                response.error = true
                response.data = "Timed out writing to the function store"
              },
              default => {
                putStatus = "backend_error"
                response.error = true
                response.data = "Function store error (fault: " + write_doc.default + ")"
              }
            )
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=PUT purpose=upload_code phase=start attempt=" + attempt)()
            backendRequestHeaders.("X-JFN-Request-ID") = spanRequestID
            backendRequestHeaders.("X-JFN-Catalog-Operation") = "upload_code"
            putDoc@CouchDB( putReq )( putRes )
            if ( is_defined( putRes.rev ) ) {
              putRevision = putRes.rev
            }

            if ( is_defined( putRes.ok ) && putRes.ok == true ) {
              response.error = false
              response.data = "Function " + request.name + " upload successful"
            } else {
              response.error = true
              response.data = "The function store rejected the document: " + putRes.reason
            }
          }
          println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
            " function=" + request.name + " version=" + spanVersion +
            " backend_member=" + p.couchdbLocation +
            " operation=PUT purpose=upload_code phase=end attempt=" + attempt +
            " http_status=" + putStatus +
            " revision=" + putRevision)()

          if ( dbMissing ) {
            scope( recreate_db ) {
              install(
                DbExists => { nullProcess },
                default => {
                  response.error = true
                  response.data = "Could not create the function store database (fault: " + recreate_db.default + ")"
                  attempt = 2   // give up
                }
              )
              createDb@CouchDB()( createRes )
            }
          } else {
            written = true
          }
        }
      }
    }]

    [ get( request )( response ) {
      spanRequestID = "not_provided"
      if ( is_defined( request.request_id ) ) {
        spanRequestID = request.request_id
      }
      spanVersion = "unknown"
      spanStatus = "200"
      spanRevision = "unknown"
      println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
        " function=" + request.name + " version=" + spanVersion +
        " backend_member=" + p.couchdbLocation +
        " operation=GET purpose=load_function phase=start")()
      backendRequestHeaders.("X-JFN-Request-ID") = spanRequestID
      backendRequestHeaders.("X-JFN-Catalog-Operation") = "load_function"
      scope( read_from_store ) {
        install(
          NotFound => {
            spanStatus = "404"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=load_function phase=end http_status=" + spanStatus)()
            throw( FunctionNotFound, "Function " + request.name + " not found" )
          },
          Unauthorized => {
            spanStatus = "401"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=load_function phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Function store rejected the credentials" )
          },
          IOException => {
            spanStatus = "transport_error"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=load_function phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Could not reach the function store: " + read_from_store.IOException )
          },
          Timeout => {
            spanStatus = "timeout"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=load_function phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Timed out reading from the function store" )
          },
          TypeMismatch => {
            spanStatus = "type_mismatch"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=load_function phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Function store returned an unexpected response: " + read_from_store.TypeMismatch )
          },
          default => {
            spanStatus = "backend_error"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=load_function phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Function store error (fault: " + read_from_store.default + ")" )
          }
        )
        getDoc@CouchDB( { name = request.name } )( doc )
        spanVersion = "checksum:" + doc.checksum
        spanRevision = doc.("_rev")
      }
      base64Decode@Checksum( doc.code )( response )
      println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
        " function=" + request.name + " version=" + spanVersion +
        " backend_member=" + p.couchdbLocation +
        " operation=GET purpose=load_function phase=end http_status=200 revision=" + spanRevision)()
    }]

    [ hash( request )( response ) {
      spanRequestID = "not_provided"
      if ( is_defined( request.request_id ) ) {
        spanRequestID = request.request_id
      }
      spanVersion = "unknown"
      spanStatus = "200"
      println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
        " function=" + request.name + " version=" + spanVersion +
        " backend_member=" + p.couchdbLocation +
        " operation=GET purpose=hash phase=start")()
      backendRequestHeaders.("X-JFN-Request-ID") = spanRequestID
      backendRequestHeaders.("X-JFN-Catalog-Operation") = "hash"
      scope( read_from_store ) {
        install(
          NotFound => {
            spanStatus = "404"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=hash phase=end http_status=" + spanStatus)()
            throw( FunctionNotFound, "Function " + request.name + " not found" )
          },
          Unauthorized => {
            spanStatus = "401"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=hash phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Function store rejected the credentials" )
          },
          IOException => {
            spanStatus = "transport_error"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=hash phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Could not reach the function store: " + read_from_store.IOException )
          },
          Timeout => {
            spanStatus = "timeout"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=hash phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Timed out reading from the function store" )
          },
          TypeMismatch => {
            spanStatus = "type_mismatch"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=hash phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Function store returned an unexpected response: " + read_from_store.TypeMismatch )
          },
          default => {
            spanStatus = "backend_error"
            println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
              " function=" + request.name + " version=" + spanVersion +
              " backend_member=" + p.couchdbLocation +
              " operation=GET purpose=hash phase=end http_status=" + spanStatus)()
            throw( BackendUnavailable, "Function store error (fault: " + read_from_store.default + ")" )
          }
        )
        getDoc@CouchDB( { name = request.name } )( doc )
      }
      response = doc.checksum
      println@Console("JFN_CATALOG_SPAN request_id=" + spanRequestID +
        " function=" + request.name + " version=checksum:" + doc.checksum +
        " backend_member=" + p.couchdbLocation +
        " operation=GET purpose=hash phase=end http_status=200 revision=" + doc.("_rev"))()
    }]

    [ remove( request )( response ) {
      // CouchDB deletes by revision: look the current one up first.
      // Like the etcd catalog, removing a function that does not exist is idempotent.
      undef( docRev )
      storeFailed = false
      scope( find_doc ) {
        install(
          NotFound => {
            nullProcess
          },
          Unauthorized => {
            storeFailed = true
            response.error = true
            response.data = "Function store rejected the credentials"
          },
          IOException => {
            storeFailed = true
            response.error = true
            response.data = "Could not remove from the function store: " + find_doc.IOException
          },
          Timeout => {
            storeFailed = true
            response.error = true
            response.data = "Timed out removing from the function store"
          },
          default => {
            storeFailed = true
            response.error = true
            response.data = "Function store error (fault: " + find_doc.default + ")"
          }
        )
        getDoc@CouchDB( { name = request.name } )( existingDoc )
        docRev = existingDoc.("_rev")
      }

      if ( !storeFailed ) {
        response.error = false
        response.data = "Function " + request.name + " removed"
        if ( is_defined( docRev ) ) {
          scope( delete_from_store ) {
            install(
              NotFound => {
                nullProcess   // somebody else removed it in the meantime: still a success
              },
              Conflict => {
                response.error = true
                response.data = "Conflict removing from the function store (concurrent update of the same function)"
              },
              Unauthorized => {
                response.error = true
                response.data = "Function store rejected the credentials"
              },
              IOException => {
                response.error = true
                response.data = "Could not remove from the function store: " + delete_from_store.IOException
              },
              Timeout => {
                response.error = true
                response.data = "Timed out removing from the function store"
              },
              default => {
                response.error = true
                response.data = "Function store error (fault: " + delete_from_store.default + ")"
              }
            )
            delDoc@CouchDB( { name = request.name, rev = docRev } )( delRes )
          }
        }
      }
    }]
  }
}
