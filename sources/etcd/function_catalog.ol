from console import Console
from runtime import Runtime
from .checksum import Checksum

type FunctionCatalogParams {
  functionCatalogLocation: string
  etcdLocation: string
  verbose: bool
}

// ETCD TYPES
type EtcdPutRequest {
  key:   string
  value: string
}

type EtcdRangeRequest {
  key: string
  range_end?: string
}

type EtcdKv {
  key: string
  value: string
  create_revision: string
  mod_revision: string
  version: string
}

type EtcdRangeResponse {
  header?: undefined
  kvs*: EtcdKv
  count?: string
}

type EtcdTxnOp {
  request_put?: EtcdPutRequest
  request_delete_range?: EtcdRangeRequest
}

type EtcdTxnRequest {
  success*: EtcdTxnOp
}

interface EtcdInterface {
  RequestResponse:
    txn(EtcdTxnRequest)(undefined),
    range(EtcdRangeRequest)(EtcdRangeResponse)
}

type FunctionCatalogRequest { name: string }
type FunctionCatalogPutRequest {
  name: string
  code: string
}
type FunctionCatalogResult {
  error: bool
  data: string
}

// Contract shared by every caller (gateway, runner, singleton).
// Faults declared here must describe *catalog-level* conditions only, so this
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

  outputPort Etcd {
    location: p.etcdLocation
    protocol: http {
      format = "json"
      osc.txn.alias = "v3/kv/txn"
      osc.txn.method = "post"
      osc.range.alias = "v3/kv/range"
      osc.range.method = "post"
    }
    interfaces: EtcdInterface
  }

  inputPort FunctionCatalogInput {
    location: p.functionCatalogLocation
    protocol: sodep
    interfaces: FunctionCatalogAPI
  }

  init {
    enableTimestamp@Console(true)()
    println@Console("Listening on " + p.functionCatalogLocation)()
  }

  main {
       [ put( request )( response ) {
         sha256@Checksum( request.code )( codeHash );

         // base64 encoding for etcd requirements
         base64Encode@Checksum( "/functions/" + request.name + "/code" )( keyCode );
         base64Encode@Checksum( request.code )( valCode );

         base64Encode@Checksum( "/functions/" + request.name + "/checksum" )( keyHash );
         base64Encode@Checksum( codeHash )( valHash );

         scope( write_to_store ) {
           install(
             IOException => {
               response.error = true
               response.data = "Could not write to the function store: " + write_to_store.IOException
             },
             Timeout => {
               response.error = true
               response.data = "Timed out writing to the function store"
             },
             default => {
               response.error = true
               response.data = "Function store error (fault: " + write_to_store.default + ")"
             }
           )
           // Write code and checksum in one atomic etcd transaction.
           // etcd commits both keys at the same revision, so an upload is
           // never applied with only one of the two keys updated.
           put_txn_req.success[0].request_put.key = keyCode;
           put_txn_req.success[0].request_put.value = valCode;
           put_txn_req.success[1].request_put.key = keyHash;
           put_txn_req.success[1].request_put.value = valHash;
           txn@Etcd( put_txn_req )( _ )

           response.error = false
           response.data = "Function " + request.name + " upload successful"
         }
      }]

      [ get( request )( response ) {
            base64Encode@Checksum( "/functions/" + request.name + "/code" )( encodedKey );
            range_req.key = encodedKey;

            scope( read_from_store ) {
              install(
                IOException => {
                  throw( BackendUnavailable, "Could not reach the function store: " + read_from_store.IOException )
                },
                Timeout => {
                  throw( BackendUnavailable, "Timed out reading from the function store" )
                },
                TypeMismatch => {
                  throw( BackendUnavailable, "Function store returned an unexpected response: " + read_from_store.TypeMismatch )
                },
                default => {
                  throw( BackendUnavailable, "Function store error (fault: " + read_from_store.default + ")" )
                }
              )
              range@Etcd( range_req )( etcd_res )
            }

            if ( #etcd_res.kvs > 0 ) {
                base64Decode@Checksum( etcd_res.kvs[0].value )( response )
            } else {
                throw( FunctionNotFound, "Function " + request.name + " not found" )
            }
      }]
      [ hash( request )( response ) {
            base64Encode@Checksum( "/functions/" + request.name + "/checksum" )( encodedKey );
            range_req.key = encodedKey;

            scope( read_from_store ) {
              install(
                IOException => {
                  throw( BackendUnavailable, "Could not reach the function store: " + read_from_store.IOException )
                },
                Timeout => {
                  throw( BackendUnavailable, "Timed out reading from the function store" )
                },
                TypeMismatch => {
                  throw( BackendUnavailable, "Function store returned an unexpected response: " + read_from_store.TypeMismatch )
                },
                default => {
                  throw( BackendUnavailable, "Function store error (fault: " + read_from_store.default + ")" )
                }
              )
              range@Etcd( range_req )( etcd_res )
            }

            if ( #etcd_res.kvs > 0 ) {
                base64Decode@Checksum( etcd_res.kvs[0].value )( response )
            } else {
                throw( FunctionNotFound, "Function " + request.name + " not found" )
            }
      }]

      [ remove( request )( response ) {
            base64Encode@Checksum( "/functions/" + request.name + "/code" )( keyCode );
            base64Encode@Checksum( "/functions/" + request.name + "/checksum" )( keyHash );

            scope( delete_from_store ) {
              install(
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
              // etcd's delete_range succeeds even when the key does not exist,
              // so removing a missing function is idempotent by design.
              // Deleting both keys in one transaction means a removal is
              // never applied with only one of the two keys deleted.
              del_txn_req.success[0].request_delete_range.key = keyCode;
              del_txn_req.success[1].request_delete_range.key = keyHash;
              txn@Etcd( del_txn_req )( _ )

              response.error = false
              response.data = "Function " + request.name + " removed"
            }
      }]
    }
}
