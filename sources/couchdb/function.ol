type FunctionRequest  {
  data?: undefined
  request_id[0,1]: string
}
type FunctionResponse { data?: undefined }

interface FunctionAPI {
  RequestResponse:
    fn( FunctionRequest )( FunctionResponse ) throws ExecutorDraining( string )
}
