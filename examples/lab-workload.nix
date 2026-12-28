# A synthetic HTTP service for validating the example. Use only on a private lab.
{
  demo = {
    image = "python@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc";
    command = [ "python" "-B" "-c" (builtins.readFile ../tests/live/service.py) "1024" ];
    port = 8080;
    healthPath = "/state";
    matchBody = true;
    memoryMiB = 1280;
    volume = { target = "/data"; sizeMiB = 512; };
  };
}
