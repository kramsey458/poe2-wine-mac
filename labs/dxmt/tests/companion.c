/* Only the optional helper path uses D3D11. The game remains on D3D12. */
#define COBJMACROS
#include <d3d11.h>
#include <stdio.h>

int main(void)
{
    const D3D_FEATURE_LEVEL level = D3D_FEATURE_LEVEL_10_0;
    D3D_FEATURE_LEVEL obtained = 0;
    ID3D11Device *device = NULL;
    ID3D11DeviceContext *context = NULL;
    HRESULT result = D3D11CreateDevice(NULL, D3D_DRIVER_TYPE_HARDWARE, NULL,
                                      D3D11_CREATE_DEVICE_BGRA_SUPPORT, &level, 1,
                                      D3D11_SDK_VERSION, &device, &obtained, &context);
    if (FAILED(result) || !device || !context || obtained != level) {
        fprintf(stderr, "FAIL companion: result=%08lx level=%x\n", (unsigned long)result, obtained);
        return 1;
    }
    ID3D11DeviceContext_Release(context);
    ID3D11Device_Release(device);
    puts("PASS companion device=10.0");
    return 0;
}
